"""
The page of `describe` for the topic `models`: the application as it is
written in code, not only as it is stored.

Everything here is read from the model classes the server was started with
(`Toolbox.models`): the docstring of the class, the description, the type, the
constraints and the default of each field, the links, the declared indexes
and the hooks. The page is built at each call from the classes themselves, so
it cannot go out of date. Nothing is read from the database and no hook is
called.
"""

from __future__ import annotations

import inspect
import re
import types
from collections.abc import Collection, Mapping
from typing import Any, Union, get_args, get_origin

from pydantic.fields import FieldInfo

from beanie._codec.ejson import to_ejson
from beanie._odm import binding
from beanie._odm.actions import ActionRegistry, HookInfo
from beanie._odm.fields.sensitive import sensitive_fields
from beanie._odm.utils.init.class_setup import declared_indexes
from beanie._odm.utils.parsing import class_key_of
from beanie._odm.utils.typing import get_model_fields
from beanie.documents import Document

_MODULE_PREFIX = re.compile(r"(?:\w+\.)+(?=\w)")
_SIMPLE = (type(None), bool, int, float, str)


NOT_CREATED = "collection: not created yet"


def _class_note(key: str) -> str:
    return (
        f"The models of this collection are a class family: each document "
        f"names its class in the field '{key}'. To write a document of a "
        f"child, put its class id in '{key}' (the ids are listed under "
        "'children' of a class); that class validates and saves it. A "
        "document with no class id is written as the root class, and an "
        "unknown class id is refused."
    )


def _family(model: type[Document]) -> dict[str, Any]:
    """What a model says of its class family: the field that names the class,
    its own class id, its immediate parent (not on the root) and the classes
    below it by class id (not on a leaf). Empty for a model with no
    family."""
    key = class_key_of(model)
    if key is None:
        return {}
    family = binding.family_of(model)
    entry: dict[str, Any] = {"class_key": key, "class_id": family.class_id}
    if family.parent is not None:
        entry["parent"] = family.parent.__name__
    if family.children:
        entry["children"] = {
            class_id: child.__name__
            for class_id, child in sorted(family.children.items())
        }
    return entry


def models_page(
    models: Mapping[str, type[Document]],
    run_hooks: Collection[str],
    not_created: Collection[str] = (),
) -> dict[str, Any]:
    """Every model with its collection, its docstring and its hook names, and
    what a write by object does with it: whether its hooks run (`run_hooks`
    is the set of collections that opted in), whether it has
    state management (which selects `SaveChanges` hooks vs `Save` hooks on
    a targeted guarded change) and whether it validates a save. A model whose
    collection is in `not_created` says so (`state`). A model of a class
    family says its class id and its place in the family, and the page
    explains the class key."""
    keys = sorted(
        {key for m in models.values() if (key := class_key_of(m)) is not None}
    )
    return {
        "models": [
            {
                "model": name,
                "collection": model.beanie_model.collection_name,
                **(
                    {"state": NOT_CREATED}
                    if model.beanie_model.collection_name in not_created
                    else {}
                ),
                **_family(model),
                "doc": _doc(model),
                "hooks": [
                    hook.name
                    for hook in ActionRegistry.hooks_of(model)
                    if hook.name is not None
                ],
                "run_hooks": model.beanie_model.collection_name in run_hooks,
                "state_management": model.beanie_model.use_state_management,
                "validates": model.beanie_model.settings.validate_on_save
                or bool(model.model_config.get("validate_assignment")),
            }
            for name, model in sorted(models.items())
        ],
        "next": "describe with topic 'models' and 'model' shows the fields, "
        "constraints, links, indexes and hooks of one model. Hooks are only "
        "listed, never run." + "".join(" " + _class_note(key) for key in keys),
    }


def model_page(
    name: str,
    model: type[Document],
    readable: Mapping[str, type[Document]],
) -> dict[str, Any]:
    """One model in detail. A link to a model that is not in `readable` is
    shown without the name of that model."""
    links = model.beanie_links.fields or {}
    open_models = set(readable.values())
    closed = {
        field
        for field, link in links.items()
        if link.document_class not in open_models
    }
    sensitive = {path.split(".")[0] for path in sensitive_fields(model)}
    return {
        "model": name,
        "collection": model.beanie_model.collection_name,
        **_family(model),
        **(
            {"class_note": _class_note(key)}
            if (key := class_key_of(model))
            else {}
        ),
        "doc": _doc(model),
        "fields": [
            _field(field, info, field in sensitive, field in closed)
            for field, info in get_model_fields(model).items()
        ],
        "links": {
            field: {"to": None, "readable": False}
            if field in closed
            else {
                "to": link.document_class.__name__,
                "kind": link.link_type.value,
            }
            for field, link in links.items()
        },
        "indexes": [
            _index(index)
            for index in declared_indexes(model, model.beanie_model.settings)
        ],
        "search_indexes": [
            {
                "name": index.name,
                "kind": type(index).__name__,
                "definition": index.build_definition(),
            }
            for index in model.search_indexes()
        ],
        "hooks": [_hook(hook) for hook in ActionRegistry.hooks_of(model)],
    }


def _doc(model: type) -> str | None:
    """The docstring the class wrote itself, not the one it inherits."""
    own = model.__dict__.get("__doc__")
    return inspect.cleandoc(own) if own else None


def _type_text(annotation: Any) -> str:
    if annotation is type(None):
        return "None"
    if isinstance(annotation, type):
        return annotation.__name__
    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        return " | ".join(_type_text(arg) for arg in get_args(annotation))
    return _MODULE_PREFIX.sub("", str(annotation))


def _plain(value: Any) -> bool:
    """Data that is the same in JSON: a default of any other kind is shown
    by its type only, so no code of the model is run to describe it."""
    if isinstance(value, list):
        return all(_plain(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _plain(item)
            for key, item in value.items()
        )
    return isinstance(value, _SIMPLE)


def _field(
    name: str, info: FieldInfo, sensitive: bool, closed: bool
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "type": "Link" if closed else _type_text(info.annotation),
        "required": info.is_required(),
    }
    if info.alias and info.alias != name:
        entry["stored_as"] = info.alias
    if info.description:
        entry["description"] = info.description
    if sensitive:
        entry["sensitive"] = True
    elif info.default_factory is not None:
        entry["default_factory"] = getattr(
            info.default_factory, "__name__", repr(info.default_factory)
        )
    elif not info.is_required():
        default = info.default
        entry["default"] = (
            default if _plain(default) else f"<{type(default).__name__}>"
        )
    constraints = [
        repr(item)
        for item in info.metadata
        if type(item).__module__.split(".")[0]
        in ("annotated_types", "pydantic")
    ]
    if constraints:
        entry["constraints"] = constraints
    return entry


def _index(index: Any) -> dict[str, Any]:
    document = dict(index.index.document)
    keys = [[key, direction] for key, direction in document.pop("key").items()]
    return {"keys": keys, **to_ejson(document)}


def _hook(hook: HookInfo) -> dict[str, Any]:
    if hook.name is None:
        return {
            "available": False,
            "direction": hook.direction.value,
            "events": [event.value for event in hook.events],
            "note": "this hook has no name and cannot be read",
        }
    return {
        "name": hook.name,
        "direction": hook.direction.value,
        "events": [event.value for event in hook.events],
        "doc": hook.doc,
    }
