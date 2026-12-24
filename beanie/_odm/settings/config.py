"""Typed configuration objects for `Document` and `View` (`beanie_config`).

`DocumentConfig` and `ViewConfig` replace the legacy inner `class Settings:`
with frozen Pydantic models that give full IDE autocomplete and static type
checking. Both `beanie_config` and legacy `class Settings:` feed the exact
same internal settings builder through the helpers in this module.
"""

from __future__ import annotations

import weakref
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field
from pymongo import IndexModel

from beanie._deprecation import warn_deprecated
from beanie._odm.cache import CacheBackend
from beanie._odm.fields.search import SearchIndex
from beanie._odm.fields.vector import AutoEmbedIndex, VectorIndex
from beanie._odm.settings.base import PositiveWholeNumber, StoredKeyName
from beanie._odm.settings.timeseries import TimeSeriesConfig
from beanie._odm.utils.inner_class import own_inner_class
from beanie.exceptions import ModelError

if TYPE_CHECKING:
    from beanie.documents import Document, View

_MISSING = object()
_WARNED_SETTINGS: weakref.WeakSet[type] = weakref.WeakSet()


class _BaseConfig(BaseModel):
    """Settings shared by `DocumentConfig` and `ViewConfig`."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        arbitrary_types_allowed=True,
    )

    name: str | None = None
    use_cache: bool = False
    cache_capacity: int = 32
    cache_expiration_time: timedelta = timedelta(minutes=10)
    cache_backend: CacheBackend | None = None
    bson_encoders: Mapping[Any, Any] = Field(default_factory=dict)
    projection: Mapping[str, Any] | None = None
    max_nesting_depths_per_field: Mapping[str, int] = Field(
        default_factory=dict
    )
    max_nesting_depth: PositiveWholeNumber = 3
    max_linked_ids: PositiveWholeNumber = 500_000


class DocumentConfig(_BaseConfig):
    """Typed configuration for a `Document` class.

    Assign to `beanie_config` on a `Document` subclass:

        class Product(Document):
            name: str
            beanie_config = DocumentConfig(name="products", use_revision=True)
    """

    class_key: StoredKeyName = "_class_id"
    class_value: str | None = None
    is_root: bool = False
    use_state_management: bool = False
    state_management_replace_objects: bool = False
    state_management_save_previous: bool = False
    validate_on_save: bool = False
    use_revision: bool = False
    use_soft_delete: bool = False
    revision_key: StoredKeyName | None = None
    deleted_key: StoredKeyName | None = None
    indexes: Sequence[
        IndexModel | str | tuple[str, Any] | Sequence[tuple[str, Any]]
    ] = Field(default_factory=tuple)
    merge_indexes: bool = False
    timeseries: TimeSeriesConfig | None = None
    search_indexes: Sequence[SearchIndex | VectorIndex | AutoEmbedIndex] = (
        Field(default_factory=tuple)
    )
    auto_embed: bool = True
    keep_nulls: bool = True
    manage_schema: bool | None = None


class ViewConfig(_BaseConfig):
    """Typed configuration for a `View` class.

    Assign to `beanie_config` on a `View` subclass:

        class CheapProduct(View):
            name: str
            beanie_config = ViewConfig(
                source=Product,
                name="cheap_products",
                pipeline=[{"$match": {"price": {"$lt": 10}}}],
            )
    """

    source: str | type[Document] | type[View]
    pipeline: Sequence[Mapping[str, Any]]


def settings_attributes(settings_class: object | None) -> dict[str, Any]:
    """Attributes of a legacy inner `Settings` class (own and inherited) as a
    new dict.

    Names are in ascending order, names with two leading underscores are
    left out, values are what reading the name from the class gives.
    """
    if settings_class is None:
        return {}
    return {
        name: getattr(settings_class, name)
        for name in dir(settings_class)
        if not name.startswith("__")
    }


def _is_base_model_class(cls: type) -> bool:
    return cls.__module__ == "beanie.documents" and cls.__name__ in (
        "Document",
        "View",
    )


def _own_raw_config(cls: type) -> Any:
    """The raw `beanie_config` value defined directly on `cls`, or `_MISSING`."""
    if _is_base_model_class(cls):
        return _MISSING
    return cls.__dict__.get("beanie_config", _MISSING)


def config_attributes(config: _BaseConfig) -> dict[str, Any]:
    """Only the fields explicitly passed to `DocumentConfig` / `ViewConfig`,
    so omitted fields keep inheritance and default resolution identical to
    inner `class Settings:`."""
    return {field: getattr(config, field) for field in config.model_fields_set}


def check_config_declaration(
    cls: type, *, expected: type[_BaseConfig]
) -> None:
    """Refuse defining both `beanie_config` and `class Settings:` on one class,
    or putting the wrong config type in `beanie_config`."""
    raw = _own_raw_config(cls)
    has_settings = own_inner_class(cls, "Settings") is not None
    if raw is not _MISSING and has_settings:
        raise ModelError(
            f"{cls.__name__} defines both beanie_config and inner class "
            "Settings. Use only one.",
            hint=(
                f"Remove inner class Settings from {cls.__name__} and keep "
                f"beanie_config = {expected.__name__}(...)."
            ),
        )
    if raw is _MISSING or raw is None:
        return
    if not isinstance(raw, expected):
        found = type(raw).__name__
        raise ModelError(
            f"{cls.__name__}.beanie_config must be a {expected.__name__}, "
            f"got {found}.",
            hint=(
                f"Set beanie_config = {expected.__name__}(...) on "
                f"{cls.__name__}."
            ),
        )


def _warn_legacy_settings(
    owner: type, expected: type[_BaseConfig], *, stacklevel: int = 5
) -> None:
    """Emit a DeprecationWarning once per class that declares inner
    `class Settings:`."""
    if owner in _WARNED_SETTINGS:
        return
    _WARNED_SETTINGS.add(owner)
    warn_deprecated(
        f"{owner.__name__}.Settings",
        f"{owner.__name__}.beanie_config = {expected.__name__}(...)",
        stacklevel=stacklevel,
    )


def own_declared_settings(
    cls: type, *, include_settings_bases: bool = False
) -> dict[str, Any]:
    """The settings attributes declared directly on `cls` itself (from its own
    `beanie_config` or its own inner `class Settings:`), or an empty dict.

    By default, for a legacy inner `class Settings:`, only attributes defined
    directly in `Settings.__dict__` are returned (not attributes inherited by
    subclassing another `Settings` class). Pass `include_settings_bases=True`
    to include inherited attributes of `Settings`.
    """
    raw = _own_raw_config(cls)
    if isinstance(raw, _BaseConfig):
        return config_attributes(raw)
    own_settings = own_inner_class(cls, "Settings")
    if own_settings is None:
        return {}
    if include_settings_bases:
        return settings_attributes(own_settings)
    return {
        name: value
        for name, value in vars(own_settings).items()
        if not name.startswith("__")
    }


def nearest_declared_settings(
    cls: type,
    *,
    expected: type[_BaseConfig] | None = None,
    warn_settings: bool = False,
) -> dict[str, Any]:
    """The settings attributes from the nearest class in `cls.__mro__` that
    declares `beanie_config` or inner `class Settings:`."""
    for base in cls.__mro__:
        raw = _own_raw_config(base)
        if isinstance(raw, _BaseConfig):
            return config_attributes(raw)
        own_settings = own_inner_class(base, "Settings")
        if own_settings is not None:
            if warn_settings and expected is not None:
                _warn_legacy_settings(base, expected)
            return settings_attributes(own_settings)
    return {}
