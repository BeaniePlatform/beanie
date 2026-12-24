"""Checks of a model that init_beanie makes before the class is set up.
Each message names the class and the field and says how to fix it."""

import sys
import types
from collections.abc import Iterable, Iterator
from typing import Annotated, Any, Union, get_args, get_origin

from pydantic import BaseModel

from beanie._odm.fields import BackLink, Link
from beanie._odm.fields.stored_file import FileRule, StoredFile
from beanie._odm.namespaces import PREFIX
from beanie._odm.stored_keys import (
    DELETED_FIELD,
    HIDDEN_ANNOTATIONS,
    hidden_field_info,
)
from beanie._odm.utils.field_shapes import validation_keys
from beanie._odm.utils.pre_init_links import link_kind_in, mentions_link
from beanie._odm.utils.typing import (
    get_extra_field_info,
    get_model_fields,
    is_model_class,
)
from beanie.documents import Document
from beanie.exceptions import InitError, ModelError

_NONE_TYPE = type(None)
_UNIONS = (Union, types.UnionType)

SUPPORTED_LINK_SHAPES = (
    "Link[X], list[Link[X]], Optional[Link[X]] (Link[X] | None), "
    "Optional[list[Link[X]]] (list[Link[X]] | None), and the same four with "
    "BackLink[X]"
)


def _unwrap_annotated(annotation: Any) -> Any:
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    return annotation


def _raise_any_id_error(cls: type) -> None:
    raise ModelError(
        f"{cls.__name__}.id cannot be typed as Any. Declare a concrete type "
        "for id.",
        hint=(
            "Document.id cannot be typed as Any; declare a concrete type "
            "(e.g. PydanticObjectId, UUID, int, str, dict[str, Any])."
        ),
    )


def check_id_annotation(cls: type) -> None:
    """An `id` annotation has one concrete type (and may allow None). A union
    of two types has no meaning for the id of a row, and bare `Any` is
    refused."""
    field = get_model_fields(cls).get("id")
    if field is None:
        return
    annotation = _unwrap_annotated(field.annotation)
    if annotation is Any:
        _raise_any_id_error(cls)
    if get_origin(annotation) not in _UNIONS:
        return
    members = [
        _unwrap_annotated(arg)
        for arg in get_args(annotation)
        if arg is not _NONE_TYPE
    ]
    if len(members) > 1:
        names = ", ".join(
            getattr(arg, "__name__", str(arg)) for arg in members
        )
        raise ModelError(
            f"{cls.__name__}.id is annotated with more than one type "
            f"({names}). An id has one type: keep one of them, for example "
            f"id: {getattr(members[0], '__name__', members[0])}.",
            hint="Annotate id with one type, for example id: PydanticObjectId.",
        )
    if members[0] is Any:
        _raise_any_id_error(cls)


def is_hidden_field(name: str, field: Any) -> bool:
    """Whether `field` is the hidden field Beanie itself puts on a class."""
    if name not in HIDDEN_ANNOTATIONS:
        return False
    table = hidden_field_info(name)
    return (
        field.annotation == table.annotation
        and field.default is None
        and field.exclude is True
    )


def check_reserved_prefix(cls: type) -> None:
    """The prefix `beanie_` is Beanie's (the name groups `beanie_state`,
    `beanie_model`, `beanie_links` and `beanie_family`), as `model_` is
    pydantic's: a field, or an alias of a field, must not start with it."""
    for name, field in get_model_fields(cls).items():
        names = [
            name,
            field.alias,
            field.serialization_alias,
            *validation_keys(field.validation_alias),
        ]
        for used in names:
            if used == name and is_hidden_field(name, field):
                continue
            if used is not None and used.startswith(PREFIX):
                raise InitError(
                    f"{cls.__name__}.{name} uses the name {used!r}, which "
                    f"starts with {PREFIX!r}. That prefix is reserved for "
                    "the name groups of Beanie.",
                    hint=f"Rename the field or its alias so that it does not "
                    f"start with {PREFIX!r}; to store the key under that "
                    "name, ask for it in the database, not in the model.",
                )


def document_method_names() -> frozenset[str]:
    """The names a field of a Document cannot take: the public methods that
    Document and its Beanie parents define (those of pydantic are its own
    matter). The one list of init_beanie and of `describe_models`."""
    return frozenset(
        name
        for klass in Document.__mro__
        if not issubclass(BaseModel, klass)
        for name, member in vars(klass).items()
        if not name.startswith("_")
        and isinstance(member, types.FunctionType | classmethod | staticmethod)
    )


def check_method_names(cls: type) -> None:
    """A field with the name of a method of Document stands in the place of
    the method, so it is refused."""
    methods = document_method_names()
    for name, info in get_model_fields(cls).items():
        if name in methods:
            stored = info.alias or name
            raise InitError(
                f"{cls.__name__}.{name} has the name of the method "
                f"Document.{name}(); the field would stand in the place of "
                "the method.",
                hint=f"Rename the field and keep the stored name with "
                f'Field(alias="{stored}"), for example {name}_value: int = '
                f'Field(alias="{stored}").',
            )


def check_hidden_marker(cls: type, ignore: bool) -> None:
    """`json_schema_extra={"hidden": True}` is not a way to hide a field:
    use `Field(exclude=True)`. With `ignore` (init_beanie's
    `ignore_hidden_marker=True`) the key is left as a plain schema extra."""
    if ignore:
        return
    for name, field in get_model_fields(cls).items():
        if get_extra_field_info(field, "hidden"):
            raise ModelError(
                f"{cls.__name__}.{name} has json_schema_extra={{'hidden': "
                f"True}}. Beanie does not hide a field with this marker: use "
                f"Field(exclude=True) to keep the field out of a dump. If the "
                f"key is yours and means something else, call "
                f"init_beanie(..., ignore_hidden_marker=True).",
                hint="Use Field(exclude=True) to keep the field out of a dump.",
            )


def _is_embedded_base_model(annotation: Any) -> bool:
    return is_model_class(annotation) and not issubclass(annotation, Document)


def _walk_for_nested_links(
    owner: type,
    annotation: Any,
    path: str,
    seen: frozenset[type],
) -> None:
    origin = get_origin(annotation)
    if origin in (Link, BackLink) or annotation in (Link, BackLink):
        return
    if _is_embedded_base_model(annotation):
        if annotation in seen:
            return
        next_seen = seen | {annotation}
        for field_name, field in get_model_fields(annotation).items():
            inner_path = f"{path}.{field_name}"
            kind = link_kind_in(field.annotation)
            if kind is not None:
                raise ModelError(
                    f"{owner.__name__}.{inner_path} declares a {kind} inside "
                    f"nested BaseModel {annotation.__name__}. {kind} fields "
                    "are supported only at the root of a Document.",
                    hint=(
                        f"Move the {kind} field from {annotation.__name__} to "
                        f"the root of {owner.__name__} (a Document)."
                    ),
                )
            _walk_for_nested_links(
                owner, field.annotation, inner_path, next_seen
            )
        return
    for argument in get_args(annotation):
        _walk_for_nested_links(owner, argument, path, seen)


def check_nested_links(cls: type) -> None:
    """`Link` and `BackLink` fields are supported only at the root of a
    `Document`, never inside a nested `BaseModel`."""
    for name, field in get_model_fields(cls).items():
        _walk_for_nested_links(cls, field.annotation, name, frozenset({cls}))


__all__ = [
    "SUPPORTED_LINK_SHAPES",
    "check_class_names",
    "check_hidden_marker",
    "check_id_annotation",
    "check_method_names",
    "check_nested_links",
    "check_reserved_prefix",
    "check_stored_file_rules",
    "check_stored_key_clash",
    "check_task_settings",
    "document_method_names",
    "is_hidden_field",
    "mentions_link",
    "unsupported_link_shape",
]


def unsupported_link_shape(
    owner: type | None, field_name: str, annotation: Any
) -> ModelError:
    where = f"{owner.__name__}.{field_name}" if owner else field_name
    return ModelError(
        f"{where} is annotated {annotation!r}: a Link or BackLink is "
        f"supported in these shapes only: {SUPPORTED_LINK_SHAPES}. "
        f"Use one of them, or keep the ids in a plain field.",
        hint="Use a supported shape, or keep the ids in a plain field.",
    )


def _field_keys(name: str, field: Any) -> list[tuple[str, str]]:
    """The names under which a field can be stored: its own name, its alias
    and its serialization alias (an alias made by an alias_generator is in
    `field.alias`)."""
    keys = [("name", name)]
    for kind in ("alias", "serialization_alias"):
        value = getattr(field, kind, None)
        if isinstance(value, str):
            keys.append((kind, value))
    keys.extend(
        ("validation_alias", key)
        for key in validation_keys(getattr(field, "validation_alias", None))
    )
    return keys


def _added_by_beanie(name: str, field: Any) -> bool:
    """The field `beanie_deleted_at` that `inject_soft_delete_field` gives a soft
    delete class (`datetime | None`, default None). A class that declares the
    field with another type or default is the user's."""
    return name == DELETED_FIELD and is_hidden_field(name, field)


def check_stored_key_clash(
    cls: type, active_keys: dict[str, str], v2_compatibility: bool
) -> None:
    """A field whose stored name is the name of a key that Beanie stores
    itself is refused. `active_keys` maps the name of the setting
    (`deleted_key`) to the key in force. Only the fields of the class are
    checked, nested models are not (the check is of the class, not of the
    data)."""
    own = set(get_model_fields(Document))
    for field_name, field in get_model_fields(cls).items():
        if field_name in own or _added_by_beanie(field_name, field):
            # `id` of Document itself carries the key, and
            # `beanie_deleted_at` is added by Beanie to a soft delete class
            continue
        for kind, stored in _field_keys(field_name, field):
            for setting, key in active_keys.items():
                if stored != key:
                    continue
                mode = " in the 2.x mode" if v2_compatibility else ""
                raise InitError(
                    f"{cls.__name__}.{field_name} is stored as {stored!r} "
                    f"(its {kind}), the same name as the key that Beanie "
                    f"stores itself{mode} ({setting}). The field would "
                    f"overwrite it.",
                    hint="Rename the field or its alias, or give the Beanie "
                    f"key another name with Settings.{setting}.",
                    code="stored_key_clash",
                )


def check_class_names(models: Iterable[type]) -> None:
    """Two different classes with one name in one init_beanie call are
    refused: a string link and the default collection name use the class
    name."""
    seen: dict[str, type] = {}
    for model in models:
        earlier = seen.setdefault(model.__name__, model)
        if earlier is not model:
            raise InitError(
                f"two classes are named {model.__name__!r}: "
                f"{earlier.__module__}.{earlier.__qualname__} and "
                f"{model.__module__}.{model.__qualname__}. A class name must "
                f"be unique among the models of one init_beanie call, because "
                f"string links and the default collection name use it. "
                f"Rename one of them (Settings.name changes only the "
                f"collection name, not the class name).",
                hint="Rename one of the two classes.",
            )


def _rule_in(metadata: Iterable[Any]) -> FileRule | None:
    """The first `FileRule` of the metadata of an annotation."""
    for item in metadata:
        if isinstance(item, FileRule):
            return item
    return None


def _file_slots(
    annotation: Any,
    rule: FileRule | None,
    path: str,
    seen: frozenset[type],
) -> Iterator[tuple[str, FileRule | None]]:
    """Every place of an annotation that holds a `StoredFile` (also in an
    optional, a list, a dict and a nested model) with the `FileRule` that
    stands over it. A link leads to a class that is checked on its own."""
    origin = get_origin(annotation)
    if origin is Annotated:
        inner, *extras = get_args(annotation)
        yield from _file_slots(inner, _rule_in(extras) or rule, path, seen)
    elif origin in (Link, BackLink) or annotation in (Link, BackLink):
        return
    elif isinstance(annotation, type) and issubclass(annotation, StoredFile):
        yield path, rule
    elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return
        for name, field in get_model_fields(annotation).items():
            yield from _file_slots(
                field.annotation,
                _rule_in(field.metadata),
                f"{path}.{name}",
                seen | {annotation},
            )
    else:
        for argument in get_args(annotation):
            yield from _file_slots(argument, rule, path, seen)


def check_stored_file_rules(cls: type) -> None:
    """Every `StoredFile` field of a class has a `FileRule` with a positive
    `max_size`. There is no default limit and no guessed number: the class
    says how big a file may be. The check is of the definition of the class,
    not of data."""
    for name, field in get_model_fields(cls).items():
        for path, rule in _file_slots(
            field.annotation,
            _rule_in(field.metadata),
            name,
            frozenset({cls}),
        ):
            limit = None if rule is None else rule.max_size
            if isinstance(limit, int) and not isinstance(limit, bool):
                if limit > 0:
                    continue
            reason = (
                "has no FileRule"
                if rule is None
                else f"has a FileRule with max_size={limit!r}, which is not a "
                "positive number of bytes"
            )
            raise InitError(
                f"{cls.__name__}.{path} is a StoredFile and {reason}. A file "
                f"field needs a limit, and Beanie does not guess one.",
                hint=(
                    "Add FileRule(max_size=...), for example "
                    f"{path}: Annotated[StoredFile, "
                    "FileRule(max_size=5_000_000)] = StoredFile()."
                ),
                code="stored_file_rule_missing",
            )


def check_task_settings(cls: Any) -> None:
    """A subclass of `Task` whose `Settings` does not inherit `Task.Settings`
    loses the queue index and the TTL index of `Task` without a word. If
    `beanie.queue` was never imported, no class can be a `Task`."""
    module = sys.modules.get("beanie.queue._task")
    task = getattr(module, "Task", None)
    if task is None or cls is task or not issubclass(cls, task):
        return
    if issubclass(cls.Settings, task.Settings):
        return
    raise InitError(
        f"{cls.__name__}.Settings does not inherit Task.Settings, so the "
        "queue index and the TTL index of Task would be lost.",
        hint=f"Settings of {cls.__name__} must inherit Task.Settings.",
        code="task_settings_not_inherited",
    )
