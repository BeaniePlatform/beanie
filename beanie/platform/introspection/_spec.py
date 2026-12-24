"""One reading of a model class for the readers of a model.

`from_models` (the IR) and `describe_models` (the description for the
notebook container) both need the same facts about a class: the collection it
is stored in, whether it is a plain document or the root or a child of a
family, its class id and the key that holds it, and the settings flags. Each
used to read them from the raw `Settings` on its own; `model_spec`
reads them once.

It works on a class nobody initialised, because the readers run where there is
no database (`beanie inspect --models`, the container), so it reads the
`Settings` of the class and of its parents, as the readers always did (a child
that writes its own `Settings` still has the collection of its root).
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from beanie._odm.settings.config import (
    nearest_declared_settings,
    own_declared_settings,
)
from beanie._odm.settings.renamed import read_setting
from beanie._odm.stored_keys import StoredKey, default_key
from beanie.documents import Document, View
from beanie.exceptions import IntrospectionError


def _own(cls: type, attribute: str) -> Any:
    """A value from the `beanie_config` or `Settings` written on `cls`
    itself."""
    return own_declared_settings(cls).get(attribute)


def _inherited(cls: type, attribute: str) -> Any:
    return nearest_declared_settings(cls).get(attribute)


def _class_key_setting(root: type) -> Any:
    """The `class_key` setting of a family root, under its old name too."""
    return read_setting(root, "class_key", partial(_inherited, root))


def _documents_above(cls: type) -> list[type[Document]]:
    """The user Document classes that `cls` inherits from, nearest first."""
    return [
        base
        for base in cls.__mro__[1:]
        if issubclass(base, Document)
        and not base.__module__.startswith("beanie.")
    ]


def family_root(cls: type[Document] | type[View]) -> type[Document] | None:
    """The topmost class with `is_root` among `cls` and its ancestors."""
    found: type[Document] | None = None
    for candidate in [cls, *_documents_above(cls)]:
        if (
            issubclass(candidate, Document)
            and _inherited(candidate, "is_root") is True
        ):
            found = candidate
    return found


def _class_id(cls: type[Document], root: type[Document]) -> str:
    own = read_setting(cls, "class_value", partial(_own, cls))
    if isinstance(own, str) and own:
        return own
    if cls is root:
        return cls.__name__
    parents = _documents_above(cls)
    return f"{_class_id(parents[0], root)}.{cls.__name__}"


def collection_name(cls: type[Document] | type[View]) -> str:
    """The collection a class is stored in: a child uses its root's."""
    root = family_root(cls)
    if root is not None and root is not cls:
        return collection_name(root)
    name = _inherited(cls, "name")
    return name if isinstance(name, str) and name else cls.__name__


def class_id_key(cls: type[Document]) -> str | None:
    """The field that names the class of a stored document, if `cls` has a root."""
    root = family_root(cls)
    if root is None:
        return None
    key = _class_key_setting(root)
    return key if isinstance(key, str) else default_key(StoredKey.CLASS)


@dataclass(frozen=True, slots=True)
class ModelSpec:
    cls: type[Document]
    collection: str
    kind: Literal["document", "root", "child"]
    root: type[Document] | None
    # the nearest user class a child inherits from (the root if none)
    parent: type[Document] | None
    class_id: str | None
    class_key: str | None
    use_soft_delete: bool
    deleted_key: str | None
    use_revision: bool
    revision_key: str | None
    use_state_management: bool
    keep_nulls: bool
    validate_on_save: bool
    use_cache: bool
    # the plain data of the time series setting, or None
    timeseries: dict[str, Any] | None


def model_spec(cls: type[Document]) -> ModelSpec:
    """The facts of one Document class that the readers of a model use."""
    if not (inspect.isclass(cls) and issubclass(cls, Document)):
        raise IntrospectionError(
            f"{cls!r} is not a Beanie document class",
            hint="Give a subclass of Document (the class, not an instance).",
        )
    root = family_root(cls)
    kind: Literal["document", "root", "child"]
    parent: type[Document] | None = None
    if root is None:
        kind = "document"
    elif root is cls:
        kind = "root"
    else:
        kind = "child"
        above = _documents_above(cls)
        parent = above[0] if above else root
    return ModelSpec(
        cls=cls,
        collection=collection_name(cls),
        kind=kind,
        root=root,
        parent=parent,
        class_id=None if root is None else _class_id(cls, root),
        class_key=class_id_key(cls),
        use_soft_delete=bool(_inherited(cls, "use_soft_delete")),
        deleted_key=_inherited(cls, "deleted_key"),
        use_revision=bool(_inherited(cls, "use_revision")),
        revision_key=_inherited(cls, "revision_key"),
        use_state_management=bool(_inherited(cls, "use_state_management")),
        keep_nulls=_inherited(cls, "keep_nulls") is not False,
        validate_on_save=bool(_inherited(cls, "validate_on_save")),
        use_cache=bool(_inherited(cls, "use_cache")),
        timeseries=_timeseries(_inherited(cls, "timeseries")),
    )


def _timeseries(config: Any) -> dict[str, Any] | None:
    """The time series setting as plain data (the field names of
    TimeSeriesConfig that are set), or None."""
    if config is None:
        return None
    return config.model_dump(mode="json", exclude_none=True)
