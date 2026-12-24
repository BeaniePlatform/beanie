"""Typing helpers (module A of the contract).

Plain functions over Python and typing objects and pydantic models. None of
them reads a database; only `set_path` changes what it is given.
"""

import datetime
import decimal
import inspect
import types
from collections.abc import Iterable, Iterator, Mapping
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    NamedTuple,
    Union,
    get_args,
    get_origin,
)

from pydantic import BaseModel
from pydantic.fields import FieldInfo

from beanie._structure import is_structure
from beanie.exceptions import ModelError

if TYPE_CHECKING:
    from beanie._odm.fields.indexed import IndexedAnnotation

_NONE_TYPE = type(None)
_UNION_ORIGINS = (Union, types.UnionType)


def _is_plain_class(candidate: Any) -> bool:
    """A real class, not a parametrized form such as `list[int]` (which
    answers True to `isinstance(x, type)` on the older Pythons)."""
    return inspect.isclass(candidate) and get_origin(candidate) is None


def is_model_class(annotation: Any) -> bool:
    """True for a class that is a pydantic model, False for all else."""
    return _is_plain_class(annotation) and issubclass(annotation, BaseModel)


def unwrap_optional(annotation: Any) -> Any | None:
    """`X` for a union of exactly `X` and `None`, else None."""
    if get_origin(annotation) not in _UNION_ORIGINS:
        return None
    members = get_args(annotation)
    if len(members) != 2 or _NONE_TYPE not in members:
        return None
    return members[0] if members[1] is _NONE_TYPE else members[1]


def value_kind(annotation: Any) -> Literal["date", "number"] | None:
    """`"date"` for a date or datetime (also optional), `"number"` for an
    int, float or Decimal (also optional), else None: a union of other types,
    a bool, a list and the like are not one kind."""
    unwrapped = unwrap_optional(annotation)
    target = annotation if unwrapped is None else unwrapped
    if not _is_plain_class(target):
        return None
    if issubclass(target, datetime.date):
        return "date"
    if issubclass(target, int | float | decimal.Decimal) and not issubclass(
        target, bool
    ):
        return "number"
    return None


def get_model_fields(model: Any) -> dict[str, Any]:
    """The fields of a model, named by the class or by one of its instances:
    field name to field info."""
    owner: Any = model if isinstance(model, type) else type(model)
    return owner.model_fields


def stored_names(model: Any) -> set[str]:
    """The names under which the model keeps its fields in the database."""
    return {
        info.alias or name for name, info in get_model_fields(model).items()
    }


class _Route(NamedTuple):
    """How one field is reached: the attribute that holds it on the model and
    the key it is stored under."""

    attribute: str
    stored: str


def _routes_of(model: Any) -> dict[str, _Route]:
    """Each name that may point at a field (its stored key and its attribute
    name) with the route of that field. A stored key beats an attribute name
    that another field has (the key `id` of `code: int = Field(alias="id")`
    is that field, not the `id` of the document); two fields that claim the
    same name go to the one declared first."""
    routes: dict[str, _Route] = {}
    named = [
        (attribute, info, _Route(attribute, info.alias or attribute))
        for attribute, info in get_model_fields(model).items()
    ]
    for _, _, route in named:
        routes.setdefault(route.stored, route)
    for attribute, info, route in named:
        for name in (attribute, info.alias):
            if name is not None:
                routes.setdefault(name, route)
    return routes


def field_names(model: Any) -> list[str]:
    """Every name that may start a path into `model`: the attribute names of
    its fields and their aliases."""
    return list(_routes_of(model))


def attribute_of(model: Any, name: str) -> str | None:
    """The attribute of the field that `name` points at (its stored key or
    its attribute name), None when no field has that name."""
    route = _routes_of(model).get(name)
    return None if route is None else route.attribute


def stored_path(model: Any, path: str) -> str:
    """Spell the first segment of a dotted `path` as the field is stored (its
    alias if it has one). The segments after it are stored keys already."""
    first, separator, remainder = path.partition(".")
    route = _routes_of(model).get(first)
    if route is None:
        return path
    return f"{route.stored}{separator}{remainder}"


def _place_in(owner: Any, name: str) -> tuple[Any, str] | None:
    """Where `name` lives inside `owner`, as `(container, key)`. A model
    gives the attribute of the matching field, a dict gives the key itself,
    anything else has no places."""
    if isinstance(owner, BaseModel):
        route = _routes_of(owner).get(name)
        return None if route is None else (owner, route.attribute)
    if isinstance(owner, dict):
        return owner, name
    return None


def _value_at(place: tuple[Any, str]) -> Any:
    container, key = place
    if isinstance(container, dict):
        return container.get(key)
    return getattr(container, key)


def _locate(value: Any, path: str) -> tuple[Any, str] | None:
    """The place a dotted path ends at. The walk gives up (None) as soon as a
    step has no place or holds None; no step is ever created."""
    names = path.split(".")
    node = value
    for name in names[:-1]:
        place = _place_in(node, name)
        if place is None:
            return None
        node = _value_at(place)
        if node is None:
            return None
    return _place_in(node, names[-1])


def find_path(value: Any, path: str) -> tuple[bool, Any]:
    """Whether a dotted path of stored keys is there, and what stands at it
    (`None` when it is not there, and also when `None` is stored)."""
    place = _locate(value, path)
    if place is None:
        return False, None
    container, key = place
    if isinstance(container, dict) and key not in container:
        return False, None
    return True, _value_at(place)


def get_path(value: Any, path: str) -> Any:
    """Read what stands at a dotted path of stored keys (None if nothing)."""
    return find_path(value, path)[1]


def set_path(value: Any, path: str, new_value: Any) -> bool:
    """Write `new_value` at a dotted path of stored keys. The answer says
    whether the place existed; if not, nothing was touched."""
    place = _locate(value, path)
    if place is None:
        return False
    container, key = place
    if isinstance(container, dict):
        container[key] = new_value
    else:
        setattr(container, key, new_value)
    return True


def get_extra_field_info(field: FieldInfo, parameter: str) -> Any:
    """Look up `parameter` in the `json_schema_extra` of a field. Only a dict
    can hold it; a function, a missing extra or a missing key give None."""
    extra = field.json_schema_extra
    return extra.get(parameter) if isinstance(extra, dict) else None


def extract_id_class(annotation: Any) -> type[Any]:
    """The class an id annotation stands for: the class itself, or the single
    non-`None` plain class of a union or `Annotated` (one level only). A union
    with more than one non-`None` type is refused."""
    if _is_plain_class(annotation):
        return annotation
    origin = get_origin(annotation)
    if origin is Annotated:
        first = get_args(annotation)[0]
        if _is_plain_class(first):
            return first
    elif origin in _UNION_ORIGINS:
        non_none = [
            arg for arg in get_args(annotation) if arg is not _NONE_TYPE
        ]
        if len(non_none) == 1 and _is_plain_class(non_none[0]):
            return non_none[0]
    raise ModelError(
        f"Unknown annotation {annotation!r}",
        hint="Annotate id with one plain type, for example id: PydanticObjectId, with or without None.",
    )


_SEQUENCE_ORIGINS = (list, set, frozenset, tuple)


def _item_mark(member: Any, where: str) -> tuple[Any, dict[str, Any]] | None:
    """The mark of the item type of a list, set or tuple
    (`list[Annotated[str, Indexed()]]`): it makes the multikey index of the
    field, as a mark on the whole list does. The call form `Indexed(str)` of
    2.x inside a list stays unread, as in 2.2.0."""
    if get_origin(member) not in _SEQUENCE_ORIGINS:
        return None
    items = get_args(member)
    if items and get_origin(items[0]) is Annotated:
        return _mark_of(items[0], where, read_call_form=False)
    return None


def _members(annotation: Any) -> list[Any]:
    """The members of a union (the annotation itself when it is not one),
    without `None`."""
    if get_origin(annotation) in _UNION_ORIGINS:
        return [m for m in get_args(annotation) if m is not _NONE_TYPE]
    return [annotation]


def _has_nested_indexed_call(mark: Any) -> bool:
    """Whether a metadata item inside `Annotated[T, ...]` is itself the result
    of `Indexed(T, ...)` (which returns `Annotated[T, IndexedAnnotation]`)."""
    from beanie._odm.fields.indexed import IndexedAnnotation

    return get_origin(mark) is Annotated and any(
        isinstance(inner, IndexedAnnotation) for inner in mark.__metadata__
    )


def _one_mark(
    marks: Iterable[Any], where: str, read_call_form: bool = True
) -> "IndexedAnnotation | None":
    """The only `IndexedAnnotation` among `marks`, None when there is none.
    The call form `Indexed(str)` counts only when `read_call_form` is set.
    A field takes one: a second one would be ignored without a word.
    A nested `Indexed(type, ...)` inside `Annotated[type, ...]` is refused."""
    from beanie._odm.fields.indexed import IndexedAnnotation

    found: list[IndexedAnnotation] = []
    for mark in marks:
        if _has_nested_indexed_call(mark):
            raise ModelError(
                f"{where}: Indexed(type, ...) cannot be nested inside "
                "Annotated[...]",
                hint="Write Annotated[str, Indexed(unique=True)].",
            )
        if isinstance(mark, IndexedAnnotation) and (
            read_call_form or not mark.from_call
        ):
            found.append(mark)
    if len(found) > 1:
        raise ModelError(
            f"{where} has two Indexed marks",
            hint="Use one Indexed(...) per field and put further indexes in Settings.indexes.",
        )
    return found[0] if found else None


def _mark_of(
    member: Any, where: str, read_call_form: bool = True
) -> tuple[Any, dict[str, Any]] | None:
    """The mark of one member of a field type: an `IndexedAnnotation` in the
    metadata of an `Annotated` (the call form `Indexed(str)` returns one), or
    in the `Annotated` inside it."""
    if get_origin(member) is Annotated:
        mark = _one_mark(member.__metadata__, where, read_call_form)
        if mark is not None:
            return mark._indexed
        return _mark_of(member.__origin__, where, read_call_form)
    return None


def get_index_attributes(
    field: FieldInfo, where: str
) -> tuple[Any, dict[str, Any]] | None:
    """Read the `(index type, options)` pair that `Indexed` left on a field
    (`where` names it in the error, `Model.field`): from the call form of the
    annotation (also inside a union with `None` or other types), else from the
    `IndexedAnnotation` among the metadata of the field, else from the
    metadata of an `Annotated` that sits inside a union
    (`Optional[Annotated[str, Indexed()]]`: pydantic keeps that metadata on
    the inner type, not on the field). The first member of a union that has a
    mark wins. Two marks on one field are a `ModelError`."""
    for member in _members(field.annotation):
        found = _mark_of(member, where)
        if found is not None:
            return found
    own = _one_mark(field.metadata, where)
    if own is not None:
        return own._indexed
    # a mark on the whole field wins over one on the items
    for member in _members(field.annotation):
        found = _item_mark(member, where)
        if found is not None:
            return found
    return None


def walk_annotation(annotation: Any) -> Iterator[tuple[bool, Any]]:
    """`(True, target)` for what a link in the annotation points to (a class
    or a ForwardRef), `(False, structure)` for a class with fields (a pydantic
    model, a dataclass or a `TypedDict`: an embedded structure that may hold
    links or marks, or a document). Optional, lists, dicts and tuples are
    looked through; what a link holds is not."""
    from beanie._odm.fields.link import BackLink, Link

    origin = get_origin(annotation)
    if origin in (Link, BackLink):
        for target in get_args(annotation):
            yield True, target
    elif origin is not None:
        for argument in get_args(annotation):
            yield from walk_annotation(argument)
    elif is_structure(annotation):
        yield False, annotation


def embedded_structures(annotation: Any) -> list[type]:
    """The embedded structures in a field type: the pydantic models,
    dataclasses and `TypedDict`s that are not documents (a document is
    another collection, with its own indexes)."""
    from beanie.documents import Document

    return [
        structure
        for is_link, structure in walk_annotation(annotation)
        if not is_link and not issubclass(structure, Document)
    ]


def holds_in_dict(annotation: Any, model: type) -> bool:
    """Whether `model` is the value of a dict in the field type
    (`dict[str, Address]`, also inside a list or an optional)."""
    origin = get_origin(annotation)
    if origin is None:
        return False
    arguments = get_args(annotation)
    if isinstance(origin, type) and issubclass(origin, Mapping) and arguments:
        if any(found is model for _, found in walk_annotation(arguments[-1])):
            return True
    return any(holds_in_dict(argument, model) for argument in arguments)
