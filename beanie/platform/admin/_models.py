"""
The model mode: the panel knows your Beanie models.

Give the panel models (and, if you like, a `ModelAdmin` for each) and it shows
the fields and types the models declare instead of guessing them from a sample,
names and groups the collections, and applies your options to the lists and the
document pages.

`ModelAdmin` is a stable interface. The rule is: options are only ever added,
and an existing option never changes its meaning. Fields are written as model
field references (`Product.name`, `-Product.created_at`, `Product.address.city`)
and plain strings work too, for fields that are only known at run time. A name
that is not a field of the model is an error at start, with a suggestion, not a
silent blank column.
"""

from __future__ import annotations

from collections.abc import (
    Callable,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from typing import Any, get_origin

from pydantic import BaseModel, ValidationError

from beanie._odm.enums import SortDirection
from beanie._odm.fields.stored_context import STORED_CONTEXT
from beanie._odm.queries.sort_keys import read_keys
from beanie._odm.utils.class_names import refuse_same_class_names
from beanie._odm.utils.close_match import close_match, close_text
from beanie._odm.utils.declared_fields import undeclared_names
from beanie._odm.utils.error_text import validation_line
from beanie._odm.utils.field_shapes import model_class_of, stored_key
from beanie._odm.utils.parsing import class_of_row
from beanie._odm.utils.stored_walk import convert_stored, validate_stored
from beanie.documents import Document
from beanie.exceptions import (
    CollectionNotInitializedError,
    QueryError,
    StoredDataError,
    UnknownClassValueError,
    ViewNotInitializedError,
)
from beanie.exceptions._admin import ModelAdminError
from beanie.platform.access._journal import (
    LIMIT_TEXT,
    HistoryTtl,
    check_ttl,
    over_the_limit,
)
from beanie.platform.admin._browse import IdTypes
from beanie.platform.introspection._ir import (
    CollectionSchema,
    FieldSchema,
    Scalar,
    TypeRef,
)
from beanie.platform.introspection._models import class_models, from_models
from beanie.platform.introspection._spec import (
    class_id_key,
    collection_name,
    family_root,
)

Fieldsets = Sequence[tuple[str | None, Mapping[str, Sequence[str]]]]
Action = Callable[..., Any]


class ModelAdmin:
    """
    How the panel shows one model. Every option is optional.

    - model_label, group, hidden: the name in the side list, the heading it
      is under, and whether it is left out of the list (it can still be opened
      by address).
    - document_label: the field that names a document wherever the panel shows
      a reference to it (`Owner.full_name`). Default: the first of name, title,
      label, full_name, username, email that the document has.
    - list_display: the columns of the table (default: the model's fields).
    - list_display_links: the columns that link to the document (default: the
      first one).
    - ordering: the default order, `-Product.created_at` for descending.
    - search_fields: fields the search box looks in (case-insensitive text).
    - list_filter: fields that get a quick filter with their common values.
    - list_per_page: the page size.
    - fields, exclude, fieldsets: what the document page shows and offers for
      editing (a field it does not show has no pencil and the in place save
      refuses it).
      `fieldsets` is `[(heading_or_None, {"fields": [...]}), ...]`.
    - actions: functions for the "with the selected" menu. See `Action`.
    - history_ttl: how long the journal keeps the changes of this model
      (a positive `datetime.timedelta`), or `Keep.FOREVER` to keep them
      without expiry. Default: the global `history_ttl`.
    - run_hooks: `False` (default) or `True`, for every write the panel makes
      to this model: edit, inline edit, delete, restore and insert, all or
      nothing. It decides only whether the hooks of the model run. One
      document is always written by object (loaded, written with the calls
      of the model, validated as its own settings say, a stale revision
      refused), with the hooks skipped where this is off. Many documents at once
      (a delete by a filter) go by query where this is off (no hook and no
      validation of the model, the revision still moves) and by object where
      it is on.
    """

    model_label: str | None = None
    document_label: Any = None
    group: str | None = None
    hidden: bool = False
    list_display: Sequence[str] = ()
    list_display_links: Sequence[str] = ()
    ordering: Sequence[Any] = ()
    search_fields: Sequence[str] = ()
    list_filter: Sequence[str] = ()
    list_per_page: int = 20
    fields: Sequence[str] = ()
    exclude: Sequence[str] = ()
    fieldsets: Fieldsets = ()
    actions: Sequence[Action] = ()
    history_ttl: HistoryTtl | None = None
    run_hooks: bool = False


# ------------------------------------------------------------------ the fields


def _nested(annotation: Any) -> type[BaseModel] | None:
    return model_class_of(annotation)


def _is_free_form(annotation: Any) -> bool:
    if annotation is Any or annotation is object:
        return True
    origin = get_origin(annotation) or annotation
    return isinstance(origin, type) and issubclass(origin, Mapping)


def _match(
    model: type[BaseModel], name: str, *, stored_only: bool
) -> tuple[str, Any] | None:
    """The stored name and the annotation of a field given by its stored name
    or, unless `stored_only`, by its Python name."""
    for key, info in model.model_fields.items():
        stored = stored_key(key, info.alias)
        if name == stored or (not stored_only and name == key):
            return stored, info.annotation
    return None


@dataclass(frozen=True)
class FieldAt:
    """A field found by a path: the path as MongoDB stores it and the
    annotation of the field."""

    path: str
    annotation: Any


def field_at(
    model: type[BaseModel], text: Any, *, stored_only: bool = False
) -> FieldAt:
    """
    The path of a field as MongoDB stores it and the annotation of the field,
    for a reference or a string.

    `Product.address.city` and `"address.city"` are the same; unless
    `stored_only`, a Python name and a stored name (an alias) are both
    understood, with `stored_only` only the names the database stores. A path
    below a free-form field goes on as written, with the annotation of that
    field. Raises `ModelAdminError` for a path that the model does not have.
    """
    parts = str(text).split(".")
    current: type[BaseModel] | None = model
    stored: list[str] = []
    annotation: Any = None
    free = False
    for index, part in enumerate(parts):
        if free:
            stored.append(part)
            continue
        if current is None:
            raise ModelAdminError(
                f"'{'.'.join(parts[:index])}' has no sub field '{part}'",
                hint="Name a field of the sub model.",
            )
        found = _match(current, part, stored_only=stored_only)
        if found is None:
            known = [
                stored_key(k, i.alias) for k, i in current.model_fields.items()
            ]
            raise ModelAdminError(
                f"'{part}' is not a field of {current.__name__}"
                f"{close_text(close_match(part, known))}",
                hint="Use one of the fields of the model.",
            )
        name, annotation = found
        stored.append(name)
        free = _is_free_form(annotation)
        current = None if free else _nested(annotation)
    return FieldAt(".".join(stored), annotation)


def field_in(models: Sequence[type[BaseModel]], text: Any) -> FieldAt:
    """
    The field of a name in a class, or in the first class of a family that
    has it (a root and its children are one page, and an option of the page
    may name a field of a child). The error is the one of the first class.
    """
    try:
        return field_at(models[0], text)
    except ModelAdminError:
        for other in models[1:]:
            try:
                return field_at(other, text)
            except ModelAdminError:
                continue
        raise


def _ordering(models: Sequence[type[BaseModel]], item: Any) -> str:
    """`"-price"`, `-Product.price` (a pair) or `"price"`, as `"-price"`. The
    key is read by the one reader of sort keys."""
    if isinstance(item, list):
        raise ModelAdminError(
            f"{item!r} is a list, an ordering key is one name or one pair",
            hint="Give each key of ordering on its own: "
            "ordering = ['price', '-name'].",
        )
    try:
        [(name, direction)] = read_keys([item])
    except QueryError as error:
        raise ModelAdminError(error.message, hint=error.beanie_hint) from error
    sign = "-" if direction == SortDirection.DESCENDING else ""
    return sign + field_in(models, name).path


# ------------------------------------------------------------------- the views


@dataclass(frozen=True)
class ModelView:
    """One model with its options, checked and ready to use."""

    model: type[Document]
    admin: ModelAdmin
    collection: str
    model_label: str
    document_label: str | None
    group: str | None
    list_display: tuple[str, ...]
    list_display_links: tuple[str, ...]
    ordering: tuple[str, ...]
    search_fields: tuple[str, ...]
    list_filter: tuple[str, ...]
    fields: tuple[str, ...]
    exclude: tuple[str, ...]
    fieldsets: tuple[tuple[str | None, tuple[str, ...]], ...]
    page_size: int
    actions: tuple[Action, ...]
    schema: CollectionSchema
    # a root with children: the field that names the class of a document, and
    # the classes by that name (empty for a plain model)
    class_key: str | None = None
    classes: Mapping[str, type[Document]] = field(default_factory=dict)

    @property
    def hidden(self) -> bool:
        return bool(self.admin.hidden)

    @property
    def declared(self) -> frozenset[str]:
        """The top level names the model has, as stored."""
        return frozenset(f.name for f in self.schema.root.fields) | {"_id"}

    def editable(self, path: str) -> bool:
        """
        Whether a top level field may be changed through the panel: the model
        has it and it is neither the id nor the field that names the class of a
        family. `fields` and `exclude` only shape what the page shows
        (`shown`), they never refuse a write.
        """
        return (
            path in self.declared and path != "_id" and path != self.class_key
        )

    def shown(self, path: str) -> bool:
        """Whether the page shows a top level field at all."""
        if path in self.exclude:
            return False
        if not self.fields or path == "_id":
            return True
        return any(f == path or f.startswith(path + ".") for f in self.fields)

    def locked_and_omitted(
        self, names: Iterable[str]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """Of the names in a document: those shown read only, those left out."""
        found = list(names)
        omit = {n for n in found if not self.shown(n)}
        locked = {n for n in found if n not in omit and not self.editable(n)}
        return frozenset(locked), frozenset(omit)

    def undeclared(self, document: Mapping[str, Any]) -> list[str]:
        """Top level names the model does not have (unless it allows extras).
        The field that names the class of a family is not one of them: it is
        how a document says which class it is."""
        return [
            name
            for name in undeclared_names(self.model_of(document), document)
            if name != self.class_key
        ]

    def model_of(self, document: Mapping[str, Any]) -> type[Document]:
        """The class a document belongs to (the root view holds children)."""
        return class_of_row(self.model, document)

    def fields_of(self, document: Mapping[str, Any]) -> frozenset[str]:
        """The top level names the class of a document has, as stored (none
        for a document that names a class the model does not know)."""
        try:
            model = self.model_of(document)
        except UnknownClassValueError:
            return frozenset()
        return frozenset(
            stored_key(key, info.alias)
            for key, info in model.model_fields.items()
        )

    def problems(
        self, document: Mapping[str, Any], *, stored: bool = False
    ) -> list[str]:
        """
        What the model says is wrong with a document, one line each. The
        whole document is judged, because a document is written as an
        object: a broken field nobody touched refuses the write. A rule of
        the whole model is judged when no field fails (pydantic skips it
        otherwise). When `stored` is True, the document comes from MongoDB
        (with untouched encrypted fields holding ciphertext), so stored
        values are decrypted before Pydantic validation.
        """
        model = self.model_of(document)
        try:
            # A model init_beanie has not seen cannot check anything: ask for
            # its settings, which raises exactly then. Building an object does
            # not raise any more.
            _ = model.beanie_model.settings
            if stored:
                validate_stored(model, dict(document))
            else:
                model.model_validate(
                    convert_stored(model, dict(document)),
                    context=STORED_CONTEXT,
                )
        except (CollectionNotInitializedError, ViewNotInitializedError):
            return [
                f"{model.__name__} is not initialised, so it cannot "
                "check this change (call init_beanie before the panel starts)"
            ]
        except StoredDataError as error:
            prefix = f"{error.field}: " if error.field else ""
            return [f"{prefix}{error.message}"]
        except ValidationError as error:
            return [validation_line(item) for item in error.errors()]
        return []


def id_types(views: Mapping[str, ModelView]) -> dict[str, tuple[TypeRef, ...]]:
    """The `_id` type each model declares, by collection: what a link to the
    collection holds."""
    return {name: view.schema.id_type for name, view in views.items()}


@dataclass(frozen=True, slots=True)
class Declared:
    """What the model declares of one field: the one scalar type it holds
    that a text can be read as (`None` for an object, a list, a mix or a type
    that has no text), whether it may be null, and for a link the collection
    it points at and the `_id` of that."""

    kind: str | None
    nullable: bool
    target: str | None = None
    target_id: FieldSchema | None = None


# the scalar types of a model that a text of the form is read as
_READ_AS = frozenset(
    {
        "string",
        "int",
        "long",
        "double",
        "decimal",
        "bool",
        "date",
        "objectId",
        "uuid",
        "dbPointer",
    }
)


def declared_fields(
    view: Any,
    document: Mapping[str, Any],
    ids: IdTypes,
) -> dict[str, Declared]:
    """What the model of a view declares of each field of a document: of the
    class the document belongs to, and of the fields it has (nothing for a
    collection without a model). `ids` are the `_id` types of the models,
    which a link is read by."""
    if view is None:
        return {}
    names = view.fields_of(document)
    found: dict[str, Declared] = {}
    for item in view.schema.root.fields:
        if item.name not in names and item.name not in document:
            continue
        kind: str | None = None
        if len(item.types) == 1 and isinstance(item.types[0], Scalar):
            only = item.types[0]
            named = str(only.bson_type)
            if named == "binData" and only.subtype == 4:
                named = "uuid"
            kind = named if named in _READ_AS else None
        target = item.hints.ref_collection if kind == "dbPointer" else None
        found[item.name] = Declared(
            kind,
            item.nullable,
            target,
            FieldSchema("_id", types)
            if (types := ids.get(target or ""))
            else None,
        )
    return found


def _paths(
    owner: str,
    option: str,
    models: Sequence[type[Document]],
    values: Iterable[Any],
    convert: Callable[[Sequence[type[BaseModel]], Any], str] | None = None,
) -> tuple[str, ...]:
    out: list[str] = []
    for value in values:
        try:
            out.append(
                field_in(models, value).path
                if convert is None
                else convert(models, value)
            )
        except ModelAdminError as error:
            raise ModelAdminError(
                f"{owner}.{option}: {error}",
                hint=error.beanie_hint
                or "Name a field of the model, as a path like address.city.",
            ) from error
    return tuple(out)


def _whole_fields(
    owner: str,
    option: str,
    models: Sequence[type[Document]],
    values: Iterable[Any],
) -> tuple[str, ...]:
    """The paths of a form rule: a form locks or leaves out a top level field
    as a whole, so a path inside a field is refused."""
    paths = _paths(owner, option, models, values)
    for path in paths:
        top = path.split(".")[0]
        if top != path:
            raise ModelAdminError(
                f"{owner}.{option}: '{path}' is inside the field '{top}', "
                "not a field of its own",
                hint=f"Name the whole top level field ('{top}'): a form "
                "locks a field, or leaves it out, as a whole.",
            )
    return paths


def _check_actions(owner: str, actions: Sequence[Any]) -> tuple[Any, ...]:
    """The actions of a model, each a function with its own name: the page
    finds an action by `__name__`."""
    names: set[str] = set()
    for action in actions:
        name = getattr(action, "__name__", None)
        if not callable(action) or not isinstance(name, str):
            raise ModelAdminError(
                f"{owner}.actions: {action!r} is not a function with a name",
                hint="Give a def or async def function; wrap a partial in a "
                "def.",
            )
        if not name.isidentifier():
            raise ModelAdminError(
                f"{owner}.actions: the function {name!r} has no usable name",
                hint="Use a def with a name, not a lambda.",
            )
        if name in names:
            raise ModelAdminError(
                f"{owner}.actions: two actions are named '{name}'",
                hint="Give each action its own function name.",
            )
        names.add(name)
    return tuple(actions)


def _refuse_unknown_options(admin: ModelAdmin) -> None:
    """A name that a `ModelAdmin` subclass (or the object) sets and that is
    not an option of `ModelAdmin` is a typo or a removed option: refused at
    start, since it would otherwise be ignored without a word."""
    known = set(ModelAdmin.__annotations__)
    given = {
        name
        for source in (*type(admin).__mro__[:-1], admin)
        if source is not ModelAdmin
        for name in vars(source)
        if not (name.startswith("__") and name.endswith("__"))
    }
    unknown = sorted(given - known)
    if unknown:
        owner = type(admin).__name__
        raise ModelAdminError(
            f"{owner}: '{unknown[0]}' is not an option of ModelAdmin",
            hint="Use one of: " + ", ".join(sorted(known)) + ".",
        )


def make_view(
    model: type[Document],
    admin: ModelAdmin,
    schema: CollectionSchema,
    classes: Mapping[str, type[Document]] | None = None,
) -> ModelView:
    owner = type(admin).__name__
    _refuse_unknown_options(admin)
    if admin.list_per_page < 1:
        raise ModelAdminError(
            f"{owner}.list_per_page must be at least 1",
            hint="Give a number from 1, for example list_per_page = 50.",
        )
    if not isinstance(admin.run_hooks, bool):
        raise ModelAdminError(
            f"{owner}.run_hooks must be True or False, got "
            f"{admin.run_hooks!r}",
            hint="Write run_hooks = True to run the hooks of the model on "
            "every write of the panel, or leave it out.",
        )
    if admin.history_ttl is not None:
        ttl = admin.history_ttl
        try:
            check_ttl(ttl)
        except ValidationError as error:
            if over_the_limit(error):
                raise ModelAdminError(
                    f"{owner}.history_ttl must be {LIMIT_TEXT}, got {ttl!r}",
                    hint=f"Pass a timedelta of {LIMIT_TEXT} (for example "
                    "timedelta(days=365)) or Keep.FOREVER.",
                ) from error
            raise ModelAdminError(
                f"{owner}.history_ttl must be a positive timedelta or Keep.FOREVER, got {ttl!r}",
                hint="Pass a positive datetime.timedelta (for example timedelta(days=365)) or Keep.FOREVER.",
            ) from error
    # a root and its children are one page: an option may name a field of a
    # child class
    family = [model, *(c for c in (classes or {}).values() if c is not model)]
    sets: list[tuple[str | None, tuple[str, ...]]] = []
    for heading, body in admin.fieldsets:
        extra = set(body) - {"fields"}
        if extra:
            raise ModelAdminError(
                f"{owner}.fieldsets: {sorted(extra)[0]!r} is not an option of "
                "a fieldset",
                hint='A fieldset is (heading, {"fields": [...]}); name the '
                "fields under the key `fields`.",
            )
        names = _paths(owner, "fieldsets", family, body.get("fields", ()))
        sets.append((heading, names))
    fields = _paths(owner, "fields", family, admin.fields)
    if not fields:
        fields = tuple(name for _, names in sets for name in names)
    return ModelView(
        model=model,
        admin=admin,
        collection=schema.name,
        model_label=admin.model_label or schema.name,
        document_label=_paths(
            owner,
            "document_label",
            family,
            [admin.document_label] if admin.document_label is not None else [],
        )[0]
        if admin.document_label is not None
        else None,
        group=admin.group,
        list_display=_paths(owner, "list_display", family, admin.list_display),
        list_display_links=_paths(
            owner, "list_display_links", family, admin.list_display_links
        ),
        ordering=_paths(owner, "ordering", family, admin.ordering, _ordering),
        search_fields=_paths(
            owner, "search_fields", family, admin.search_fields
        ),
        list_filter=_paths(owner, "list_filter", family, admin.list_filter),
        fields=fields,
        exclude=_whole_fields(owner, "exclude", family, admin.exclude),
        fieldsets=tuple(sets),
        page_size=admin.list_per_page,
        actions=_check_actions(owner, admin.actions),
        schema=schema,
        class_key=class_id_key(model) if classes else None,
        classes=dict(classes or {}),
    )


@dataclass
class ModelCatalog:
    """The models of a project mode panel; empty for a plain database."""

    views: dict[str, ModelView] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        models: Iterable[type[Document]],
        registry: Mapping[type[Document], ModelAdmin | type[ModelAdmin]]
        | None = None,
    ) -> ModelCatalog:
        found = list(models)
        registry = registry or {}
        for model in registry:
            if model not in found:
                found.append(model)
        schemas = {c.name: c for c in from_models(found).collections}
        views: dict[str, ModelView] = {}
        # a root and its children share a collection: the one class above all
        # the others is its page; with none, there is nothing to choose from
        chosen: dict[str, type[Document]] = {}
        for name in dict.fromkeys(collection_name(m) for m in found):
            members = [m for m in found if collection_name(m) == name]
            top = next(
                (m for m in members if all(issubclass(o, m) for o in members)),
                None,
            )
            if top is None:
                root = next(r for m in members if (r := family_root(m)))
                raise ModelAdminError(
                    f"{', '.join(sorted(m.__name__ for m in members))} share "
                    f"the collection {name!r} and no one class is above all "
                    "of them",
                    hint=f"Add the root {root.__name__} of the family to the panel.",
                )
            chosen[name] = top
        refuse_same_class_names(chosen.values())
        for model, given in registry.items():
            page = chosen[collection_name(model)]
            if page is not model:
                owner = given if isinstance(given, type) else type(given)
                raise ModelAdminError(
                    f"{owner.__name__} is set for {model.__name__}, a child "
                    f"of {page.__name__}, and the panel has one page for the "
                    "whole family",
                    hint="A root and its children are one page. Put the "
                    f"options in the ModelAdmin of {page.__name__} and take "
                    f"{model.__name__} out of the registry.",
                )
        for name, model in chosen.items():
            entry = registry.get(model)
            admin = entry() if isinstance(entry, type) else entry
            family = [m for m in found if collection_name(m) == name]
            views[name] = make_view(
                model,
                admin or ModelAdmin(),
                schemas[name],
                class_models(family),
            )
        return cls(views)

    def __bool__(self) -> bool:
        return bool(self.views)

    def view(self, collection: str) -> ModelView | None:
        return self.views.get(collection)

    def sections(self, names: Sequence[str]) -> list[dict[str, Any]]:
        """
        The side list: collections of models by group, then the others.
        Hidden models are left out. Each entry is `{name, label}`.
        """
        groups: dict[tuple[int, str], list[dict[str, str]]] = {}
        for name in names:
            view = self.views.get(name)
            if view is not None and view.hidden:
                continue
            if view is None:
                rank, heading = (
                    (2, "Other collections") if self.views else (1, "")
                )
            elif view.group:
                rank, heading = 0, view.group
            else:
                rank, heading = 1, ""
            label = view.model_label if view is not None else name
            groups.setdefault((rank, heading), []).append(
                {"name": name, "label": label}
            )
        return [
            {
                "group": key[1] or None,
                "entries": sorted(groups[key], key=_label),
            }
            for key in sorted(groups)
        ]


def _label(item: Mapping[str, str]) -> str:
    return item["label"].lower()
