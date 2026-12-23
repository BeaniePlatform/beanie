import importlib
import inspect
import warnings
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

from pydantic import BaseModel

from beanie._odm.actions import ActionDirections, ActionRegistry, EventTypes
from beanie._odm.cache import (
    LRUCache,
    check_backend,
    forget_cache,
    register_cache,
)
from beanie._odm.embedding import register_embedding_action
from beanie._odm.settings.document import DocumentSettings
from beanie._odm.settings.renamed import RENAMED_SETTINGS, warn_old_names
from beanie._odm.settings.view import ViewSettings
from beanie._odm.stored_keys import StoredKey, _resolve_key
from beanie._odm.utils.close_match import close_match, close_text
from beanie._odm.utils.encoder import check_bson_encoders
from beanie._odm.utils.init.model_checks import check_stored_key_clash
from beanie._odm.utils.inner_class import (
    inner_class,
    inner_class_owner,
    own_inner_class,
)
from beanie._odm.utils.typing import field_names
from beanie._odm.views import View
from beanie._pipeline import pipeline_sources
from beanie._renames import by_old, load
from beanie.documents import Document
from beanie.exceptions import (
    ChangeTrackingWarning,
    InitError,
    ModelError,
)


@dataclass(frozen=True, slots=True)
class PutBack:
    """How to put one class back as it was before an init set it up. The
    class is kept so that `InitResult.close()` can tell whether the class
    still belongs to its init."""

    cls: type
    restore: Callable[[], None]

    def __call__(self) -> None:
        self.restore()


# Small, stateless helpers shared across Document/View
# initialization - none of these need per-`Initializer` state, so they
# stay plain functions rather than methods on any one initializer class.


def check_models_given(
    document_models: Sequence[object], message: str, call: str
) -> None:
    """The one refusal of a call that names no model: `init_beanie` and
    `add_database` set up nothing for an empty list."""
    if not document_models:
        raise InitError(
            message,
            hint="Pass the classes the database is for: "
            f"{call}(db, document_models=[Product, Order]).",
            code="no_models",
        )


def get_model(dot_path: str) -> "type[Document] | type[View]":
    """
    Resolve a dotted path like `"package.module.ClassName"` to the
    actual class object, for callers of `init_beanie` that pass
    `document_models` as strings instead of class references.
    """
    try:
        module_name, class_name = dot_path.rsplit(".", 1)
    except ValueError:
        raise InitError(
            f"'{dot_path}' doesn't have a '.' separating a module path "
            "from a class name, e.g. 'path.to.your.module.ModelClass'",
            hint="Give a list of models, not one string, and a dotted path "
            "such as 'app.models.User' for each item.",
            code="model_path_without_dot",
        ) from None

    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        raise InitError(
            f"the model path '{dot_path}' names the module '{module_name}', "
            "which cannot be imported",
            hint=f"Check the spelling of the module '{module_name}' and that "
            "its package is installed, or give the class itself instead of "
            "the path.",
            code="model_module_missing",
        ) from error

    try:
        return getattr(module, class_name)
    except AttributeError:
        raise InitError(
            f"'{module_name}' has no class called '{class_name}'",
            hint=f"Check the name '{class_name}' in the model path "
            f"'{dot_path}'.",
            code="model_class_missing",
        ) from None


def unknown_settings(
    settings_vars: dict[str, Any], known: Iterable[str]
) -> list[str]:
    """Public names in the `Settings` class that Beanie has no setting for."""
    known_names = set(known)
    return sorted(
        name
        for name in settings_vars
        if not name.startswith("_") and name not in known_names
    )


def unknown_settings_error(
    cls: type, names: list[str], known: Iterable[str]
) -> ModelError:
    lines = []
    removed_hints = []
    gone = {e.old_name: e for e in load() if e.old_module == "Settings"}
    for name in names:
        if name in gone:
            lines.append(
                f"'{name}' was removed in Beanie 3.0: {gone[name].hint}."
            )
            removed_hints.append(gone[name].hint)
            continue
        offer = close_text(close_match(name, known))
        lines.append(f"'{name}'{offer or '.'}")
    hint = (
        " ".join(f"{h}." for h in removed_hints)
        if removed_hints and len(removed_hints) == len(names)
        else "Rename or remove the attribute, or call "
        "init_beanie(..., strict_settings=False)."
    )
    return ModelError(
        f"{cls.__name__}.Settings has attributes Beanie does not know: "
        + " ".join(lines)
        + " To keep attributes of your own in Settings, "
        "call init_beanie(..., strict_settings=False).",
        hint=hint,
    )


def translate_old_names(cls: type, settings_vars: dict[str, Any]) -> None:
    """Move the old names of settings to the new ones, in place, before the
    names are checked. An old name alone works and warns (once for the
    class); both names with one value work and warn; both names with
    different values are an error."""
    old_names = [name for name in RENAMED_SETTINGS if name in settings_vars]
    for old in old_names:
        new = RENAMED_SETTINGS[old]
        value = settings_vars.pop(old)
        if new in settings_vars and settings_vars[new] != value:
            raise ModelError(
                f"{cls.__name__}.Settings sets {old} and {new} to "
                f"different values ({value!r} and {settings_vars[new]!r}). "
                f"{old} is the old name of {new}: set only {new}.",
                hint=f"Set only {new} and remove {old}.",
            )
        settings_vars[new] = value
    warn_old_names(cls, old_names, stacklevel=4)


def settings_attributes(settings_class: object | None) -> dict[str, Any]:
    """Attributes of a Settings class (own and inherited) as a new dict.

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


def active_keys(settings: DocumentSettings) -> dict[str, str]:
    """The keys Beanie stores in a document of this class, by the name of the
    setting that names them: the class key of a family, the revision key with
    `use_revision`, the deleted key with `use_soft_delete`."""
    keys: dict[str, str] = {}
    if settings.is_root:
        keys["class_key"] = settings.class_key
    if settings.use_revision and settings.revision_key is not None:
        keys["revision_key"] = settings.revision_key
    if settings.use_soft_delete and settings.deleted_key is not None:
        keys["deleted_key"] = settings.deleted_key
    return keys


_INHERITED_DOCUMENT_SETTINGS = (
    "use_soft_delete",
    "use_revision",
    "use_state_management",
    "validate_on_save",
)


def _inherit_document_settings(
    cls: type[Document], settings_vars: dict[str, Any]
) -> None:
    """Inherit safety and lifecycle flags from ancestor `Document.Settings`
    classes along the MRO when `cls` does not explicitly set them (nearer
    ancestor wins per key)."""
    inherited: dict[str, Any] = {}
    for base in reversed(cls.__mro__[1:]):
        if not (
            isinstance(base, type)
            and issubclass(base, Document)
            and base is not Document
        ):
            continue
        ancestor_settings = own_inner_class(base, "Settings")
        if ancestor_settings is None:
            continue
        attrs = settings_attributes(ancestor_settings)
        for key in _INHERITED_DOCUMENT_SETTINGS:
            if key in attrs:
                inherited[key] = attrs[key]
    for key, value in inherited.items():
        settings_vars.setdefault(key, value)


def _declared_settings(
    cls: type[Document] | type[View], strict: bool
) -> dict[str, Any]:
    """The attributes of the `Settings` class of `cls`, checked."""
    settings_vars = settings_attributes(inner_class(cls, "Settings"))
    translate_old_names(cls, settings_vars)
    if issubclass(cls, Document):
        _inherit_document_settings(cls, settings_vars)
    if "union_doc" in settings_vars:
        raise InitError(
            f"{cls.__name__}: the Settings key 'union_doc' was removed. "
            + (by_old()["beanie", "UnionDoc"].hint or ""),
            hint="Make an empty root class with Settings.is_root = True and let each member class inherit it.",
        )
    settings_model: type[BaseModel] | None = None
    if issubclass(cls, Document):
        settings_model = DocumentSettings
    elif issubclass(cls, View):
        settings_model = ViewSettings
    if settings_model is not None and strict:
        known = settings_model.model_fields
        unknown = unknown_settings(settings_vars, known)
        if unknown:
            raise unknown_settings_error(cls, unknown, known)
    # a backend without the members of CacheBackend is refused by name here,
    # before pydantic would turn the error into a ValidationError
    check_backend(settings_vars.get("cache_backend"))
    check_bson_encoders(cls, settings_vars.get("bson_encoders"))
    return settings_vars


def build_document_settings(
    cls: type[Document], strict: bool = True, v2_compatibility: bool = False
) -> DocumentSettings:
    """
    The settings a document class declares now, made and checked but not put
    on the class: init publishes them once, when everything of the class is
    ready.
    """
    settings = DocumentSettings.model_validate(_declared_settings(cls, strict))
    settings.v2_compatibility = v2_compatibility
    settings.revision_key = _resolve_key(
        StoredKey.REVISION, settings.revision_key, v2_compatibility
    )
    settings.deleted_key = _resolve_key(
        StoredKey.DELETED, settings.deleted_key, v2_compatibility
    )
    check_stored_key_clash(
        cls, active_keys(settings), v2_compatibility=v2_compatibility
    )
    return settings


def build_view_settings(cls: type[View], strict: bool = True) -> ViewSettings:
    """The settings a view declares now, made and checked (init publishes
    them with the rest of the class)."""
    return ViewSettings.model_validate(_declared_settings(cls, strict))


def pipeline_dependencies(stages: object) -> set[str]:
    """Names of the other collections a view pipeline reads (`$lookup`,
    `$graphLookup`, `$unionWith`, also nested): the one rule of
    `beanie._pipeline`."""
    return set(pipeline_sources(stages))


def init_cache(cls) -> None:
    """
    Init model's cache. The cache of an earlier setup of the class is dropped
    first, with its registration, so a repeated init with `use_cache` off
    leaves no cache behind.
    :return: None
    """
    forget_cache(cls)
    if cls.beanie_model.settings.use_cache:
        settings = cls.beanie_model.settings
        collection = settings.attached_collection
        codec_options = (
            None if collection is None else collection.codec_options
        )
        # `is not None`: a backend with nothing in it is falsy and is still
        # the backend of the user
        backend = settings.cache_backend
        if backend is None:
            backend = LRUCache(
                capacity=settings.cache_capacity,
                expiration_time=settings.cache_expiration_time,
                codec_options=codec_options,
            )
        # A write to the collection of the model, or for a view to its
        # source or to a collection its pipeline reads, invalidates the cache.
        depends_on: set[str] = set()
        if issubclass(cls, View):
            if isinstance(settings.source, str):
                depends_on.add(settings.source)
            depends_on |= pipeline_dependencies(settings.pipeline)
        # a fetched link is part of the cached result: a write to the
        # collection of a linked class makes the result stale
        links = cls.beanie_links.fields or {}
        register_cache(
            cls,
            backend,
            settings.name,
            depends_on,
            [info.document_class for info in links.values()],
        )


class _ActionFunction(Protocol):
    """Shape `register_action()` (in `beanie._odm.actions`) attaches to a
    `before_event`/`after_event`/`before_field_change`-decorated function -
    `inspect.isfunction` only narrows to `FunctionType`, which doesn't know
    about these dynamically-assigned attributes. `watched_fields` is only
    there on a `before_field_change` hook."""

    has_action: bool
    event_types: list[EventTypes]
    action_direction: ActionDirections
    parallel: bool
    watched_fields: tuple[str, ...]

    def __call__(self, *args: object, **kwargs: object) -> object: ...


def _check_paths(cls, where: str, paths) -> None:
    known = set(field_names(cls))
    unknown = [path for path in paths if path.split(".")[0] not in known]
    if unknown:
        raise ModelError(
            f"{cls.__name__}: {where} names unknown field(s) {unknown}",
            hint="Use names of fields of the model.",
        )


def _warn_if_changes_are_invisible(cls, f) -> None:
    settings = cls.beanie_model.settings
    if not getattr(f, "watched_fields", ()):
        return
    if isinstance(settings, DocumentSettings) and (
        not settings.use_state_management
    ):
        warnings.warn(
            f"{cls.__name__}.{f.__name__} (@before_field_change) cannot tell "
            "what changed because use_state_management is off, so it runs on "
            "every write. Turn state management on to run it only when a "
            "watched field changed.",
            ChangeTrackingWarning,
            stacklevel=2,
        )


def _check_watched_fields(cls, f) -> None:
    _check_paths(
        cls,
        f"{f.__name__} (@before_field_change)",
        getattr(f, "watched_fields", ()),
    )


def _declared_names(cls) -> list[str]:
    """Attribute names in declaration order, base classes first (`dir()`
    sorts them, which would run actions in alphabetical order)."""
    names: dict[str, None] = {}
    for klass in reversed(cls.__mro__):
        for name in vars(klass):
            names.setdefault(name)
    return list(names)


def init_actions(cls) -> None:
    """
    Init event-based actions
    """
    ActionRegistry.clean_actions(cls)
    for attr in _declared_names(cls):
        # a name that starts with two underscores as it is stored on the class
        # (`__init__`, `__x__`) is not read. A hook written `def __x(self)` in
        # a class body is name-mangled by Python to `_Class__x`, one leading
        # underscore, so it is read and runs like any other hook.
        if attr.startswith("__"):
            continue

        f = getattr(cls, attr)
        is_action = inspect.isfunction(f) and hasattr(f, "has_action")
        if is_action:
            action_f = cast(_ActionFunction, f)
            _check_watched_fields(cls, f)
            _warn_if_changes_are_invisible(cls, f)
            ActionRegistry.add_action(
                document_class=cls,
                event_types=action_f.event_types,
                action_direction=action_f.action_direction,
                funct=f,
            )
    if isinstance(cls.beanie_model.settings, DocumentSettings):
        register_embedding_action(cls)


def check_removed_collection_class(
    cls: type[Document] | type[View],
) -> None:
    owner = inner_class_owner(cls, "Collection")
    if owner is None:
        return
    raise ModelError(
        f"{owner.__name__}: the inner class Collection was removed in "
        "Beanie 3, a class with it cannot be used",
        hint="Write class Settings instead of the class Collection, for "
        "example class Settings: name = 'collection_name'.",
    )
