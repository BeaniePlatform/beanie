"""
Pure parts of setting up a `Document` class: what a class will look like
(its plan), what it declares for a collection that several classes share,
and how to put the plan in place or take it back. Nothing here talks to a
server.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import ValidationError
from pydantic.fields import FieldInfo
from pymongo import IndexModel

from beanie._odm import binding, process_state
from beanie._odm.actions import ActionDirections, ActionRegistry, EventTypes
from beanie._odm.cache import cache_state_of, restore_cache
from beanie._odm.fields import IndexModelField
from beanie._odm.registry import DocsRegistry
from beanie._odm.settings.document import DocumentSettings
from beanie._odm.settings.renamed import old_name_of, warn_old_names
from beanie._odm.settings.timeseries import TimeSeriesConfig
from beanie._odm.utils.class_plans import forget_class_plans
from beanie._odm.utils.init.shared import build_document_settings
from beanie._odm.utils.inner_class import own_inner_class
from beanie._odm.utils.typing import (
    embedded_structures,
    get_index_attributes,
    get_model_fields,
    holds_in_dict,
)
from beanie._structure import structure_fields
from beanie.documents import Document
from beanie.exceptions import InitError, ModelError, NotSupportedError


@dataclass
class ClassPlan:
    """What one class will be, decided before anything is changed."""

    cls: type[Document]
    settings: DocumentSettings
    parent: type[Document] | None
    top: type[Document] | None
    class_id: str | None
    own_class_id_value: str | None
    collection_name: str
    own_name: str | None = None


def document_bases(cls: type) -> list[type[Document]]:
    return [
        base
        for base in cls.__bases__
        if isinstance(base, type) and issubclass(base, Document)
    ]


def _own_settings_name(cls: type[Document]) -> str | None:
    """The collection name `cls` itself declares in its own `Settings`
    (not inherited from a base), or None."""
    own_settings = own_inner_class(cls, "Settings")
    if own_settings is None:
        return None
    name = vars(own_settings).get("name")
    return name if isinstance(name, str) and name else None


def _named_ancestor(cls: type[Document]) -> tuple[type[Document], str] | None:
    """The nearest non-Document ancestor that declares its own `Settings.name`,
    skipping built-in `beanie.auth` models whose subclasses get their own
    default collection name."""
    for base in cls.__mro__[1:]:
        if (
            isinstance(base, type)
            and issubclass(base, Document)
            and base is not Document
            and not base.__module__.startswith("beanie.auth.")
        ):
            name = _own_settings_name(base)
            if name is not None:
                return base, name
    return None


def _missing_subclass_name_error(
    cls: type[Document], ancestor: type[Document], ancestor_name: str
) -> InitError:
    return InitError(
        f"{cls.__name__} inherits from {ancestor.__name__} "
        f"(which sets Settings.name = {ancestor_name!r}) outside an "
        f"is_root class family, but does not declare its own Settings.name. "
        f"In Beanie 3, a non-family subclass does not inherit its parent's "
        f"collection name and would silently use a separate collection.",
        hint=(
            f"Set Settings.name explicitly on {cls.__name__} "
            f"(for its own collection), or set is_root = True on "
            f"{ancestor.__name__}.Settings if they share a polymorphic family."
        ),
    )


def _own_collection_name(
    cls: type[Document], settings: DocumentSettings
) -> str:
    """The collection name of a class outside a family (or at its root):
    a subclass of another Document does not inherit the parent's
    `Settings.name` unless it sets `Settings.name` itself."""
    bases = document_bases(cls)
    if bases and bases[0] is not Document:
        return _own_settings_name(cls) or cls.__name__
    return settings.name or cls.__name__


def _own_class_id_value(cls: type[Document]) -> str | None:
    own_settings = own_inner_class(cls, "Settings")
    if own_settings is None:
        return None
    own = vars(own_settings)
    # the old name of the setting still counts
    if "class_value" in own:
        return own["class_value"]
    old = old_name_of("class_value")
    if old is not None and old in own:
        warn_old_names(cls, [old])
        return own[old]
    return None


def _writes_projection(cls: type[Document]) -> bool:
    """Whether the class writes `projection` in its own `Settings`."""
    own_settings = own_inner_class(cls, "Settings")
    return own_settings is not None and "projection" in vars(own_settings)


def children_of(top: type[Document]) -> Mapping[str, type[Document]]:
    """The members a family top knows now (none before it is set up)."""
    return binding.family_of(top).children


def _family_top(member: type[Document]) -> type[Document]:
    top = member
    while (parent := binding.family_of(top).parent) is not None:
        top = parent
    return top


def _other_class_of_the_name(first: type, second: type) -> InitError:
    return InitError(
        f"{second.__name__} is set up in a class family that already has a "
        f"class of this name: {first.__module__}.{first.__qualname__} and "
        f"{second.__module__}.{second.__qualname__} are two classes. The "
        "second would take the class id of the first, and the rows of the "
        "first would be read as the second.",
        hint="Rename one of the classes, or give one of them another "
        "Settings.class_value.",
    )


def _clash(first: type, second: type, class_id: str) -> NotSupportedError:
    return NotSupportedError(
        f"{first.__name__} and {second.__name__} of one class family have "
        f"the same class id '{class_id}'. Give one of them another "
        "class_value.",
        hint="Give one of the two classes another Settings.class_value.",
    )


def read_settings(
    cls: type[Document], strict: bool, v2_compatibility: bool = False
) -> DocumentSettings:
    """The settings the class declares now, without installing them."""
    return build_document_settings(
        cls, strict=strict, v2_compatibility=v2_compatibility
    )


def plan_of_set_up_class(cls: type[Document]) -> ClassPlan:
    """The plan of a class that is already set up, read from the class."""
    settings = cls.beanie_model.settings
    family = binding.family_of(cls)
    top = _family_top(cls) if family.inited else None
    return ClassPlan(
        cls=cls,
        settings=settings,
        parent=family.parent if top is not None else None,
        top=top,
        class_id=family.class_id,
        own_class_id_value=None,
        collection_name=settings.name or cls.__name__,
    )


def _inherit_class_key(
    cls: type[Document], settings: DocumentSettings, top: type[Document]
) -> None:
    """A class family has one class key: the one of its root. A child that
    declares its own `Settings` without `class_key` takes it from the root
    (its own `Settings` replaces the settings of the parent, but the key is
    not a setting of one class); a child that declares another one is
    refused."""
    family_key = top.beanie_model.settings.class_key
    if "class_key" in settings.model_fields_set and (
        settings.class_key != family_key
    ):
        raise InitError(
            f"{cls.__name__}.Settings sets class_key = "
            f"{settings.class_key!r}, but its class family root "
            f"{top.__name__} uses {family_key!r}. A class family has one "
            "class key.",
            hint=f"Remove class_key from {cls.__name__}.Settings, or set it "
            f"on {top.__name__}.Settings only.",
        )
    settings.class_key = family_key


def make_plan(
    cls: type[Document], settings: DocumentSettings, parent: type[Document]
) -> ClassPlan:
    in_family = parent is not Document and binding.family_of(parent).inited
    own_value = _own_class_id_value(cls)
    own_name = _own_settings_name(cls)
    if not in_family and own_name is None:
        named = _named_ancestor(cls)
        if named is not None:
            raise _missing_subclass_name_error(cls, named[0], named[1])
    collection_name = (
        (parent.beanie_model.settings.name or cls.__name__)
        if in_family
        else _own_collection_name(cls, settings)
    )
    plan = ClassPlan(
        cls=cls,
        settings=settings,
        parent=parent if in_family else None,
        top=None,
        class_id=None,
        own_class_id_value=own_value,
        collection_name=collection_name,
        own_name=own_name,
    )
    if in_family:
        plan.top = _family_top(parent)
        _inherit_class_key(cls, settings, plan.top)
        plan.class_id = (
            own_value
            if own_value is not None
            else f"{binding.family_of(parent).class_id}.{cls.__name__}"
        )
        known: dict[str | None, type[Document]] = {
            binding.family_of(plan.top).class_id: plan.top
        }
        known.update(children_of(plan.top))
        taken = known.get(plan.class_id)
        if taken is not None and not same_class(taken, cls):
            if taken.__name__ == cls.__name__:
                raise _other_class_of_the_name(taken, cls)
            raise _clash(taken, cls, plan.class_id)
    elif settings.is_root:
        plan.top = cls
        plan.class_id = own_value if own_value is not None else cls.__name__
    if plan.top is not None and _writes_projection(cls):
        raise NotSupportedError(
            f"{cls.__name__} belongs to a class family and sets "
            "Settings.projection. A read of a family returns documents of "
            "several classes, and one projection cannot fit them all.",
            hint="Remove Settings.projection from the class, or take it out of the class family.",
        )
    return plan


class CallModels:
    """The Document classes of one init_beanie call, known before the first
    of them is set up, with the settings each of them declares now."""

    def __init__(
        self, strict: bool = True, v2_compatibility: bool = False
    ) -> None:
        self.strict = strict
        self.v2_compatibility = v2_compatibility
        self.models: list[type[Document]] = []
        self._settings: dict[type, DocumentSettings | None] = {}

    def announce(self, models: Iterable[type]) -> None:
        self.models = [
            model
            for model in models
            if isinstance(model, type)
            and issubclass(model, Document)
            and model is not Document
        ]
        self._settings.clear()

    def settings_of(self, model: type[Document]) -> DocumentSettings | None:
        if model not in self._settings:
            try:
                self._settings[model] = read_settings(
                    model, self.strict, self.v2_compatibility
                )
            except (ModelError, ValidationError):
                # The class reports its own problem when it is set up.
                self._settings[model] = None
        return self._settings[model]

    def resolve(self, model: type[Document]) -> DocumentSettings:
        return self.settings_of(model) or model.beanie_model.settings

    def top_of(self, model: type[Document]) -> type[Document] | None:
        farthest_first = [
            base
            for base in reversed(model.__mro__)
            if isinstance(base, type)
            and issubclass(base, Document)
            and base is not Document
        ]
        for base in farthest_first:
            found = self.settings_of(base)
            if found is not None and found.is_root:
                return base
        return None

    def siblings(
        self, plan: "ClassPlan"
    ) -> list[tuple[type[Document], DocumentSettings]]:
        """The other classes of the call that share the collection."""
        found = []
        for model in self.models:
            if identity_of(model) == identity_of(plan.cls):
                continue
            declared = self.settings_of(model)
            if declared is None:
                continue
            if self.collection_of(model) == plan.collection_name:
                found.append((model, declared))
        return found

    def collection_of(self, model: type[Document]) -> str | None:
        """The name of the collection the class will use, decided without
        setting the class up."""
        declared = self.settings_of(model)
        if declared is None:
            return None
        top = self.top_of(model)
        if top is not None and top is not model:
            return self.collection_of(top)
        return _own_collection_name(model, declared)


def group_members(
    plan: ClassPlan, call: CallModels | None = None
) -> list[tuple[type[Document], DocumentSettings]]:
    """The other classes that live in the collection of the plan: the ones
    of this call (with the settings they declare now) and the ones that were
    set up before."""
    ahead = call.siblings(plan) if call is not None else []
    skipped = {identity_of(model) for model, _ in ahead}
    skipped.add(identity_of(plan.cls))
    earlier: list[type[Document]] = []
    if plan.top is not None:
        earlier.extend([plan.top, *children_of(plan.top).values()])
    return [
        *(
            (model, model.beanie_model.settings)
            for model in earlier
            if identity_of(model) not in skipped
        ),
        *ahead,
    ]


def _config_options(config: TimeSeriesConfig) -> dict[str, Any]:
    query = config.build_query("-")
    options = dict(query["timeseries"])
    if "expireAfterSeconds" in query:
        options["expireAfterSeconds"] = query["expireAfterSeconds"]
    return options


_OPTION_NAMES = {
    "timeField": "time_field",
    "metaField": "meta_field",
    "granularity": "granularity",
    "bucketMaxSpanSeconds": "bucket_max_span_seconds",
    "bucketRoundingSeconds": "bucket_rounding_seconds",
    "expireAfterSeconds": "expire_after_seconds",
}


def option_name(server_name: str) -> str:
    return _OPTION_NAMES[server_name]


def server_options(config: TimeSeriesConfig) -> dict[str, Any]:
    """The options of a time series setting, under the server's names."""
    return _config_options(config)


def check_time_series_group(
    plan: ClassPlan, config: TimeSeriesConfig, call: CallModels | None = None
) -> None:
    mine = _config_options(config)
    for other, other_settings in group_members(plan, call):
        theirs_config = other_settings.timeseries
        if theirs_config is None:
            continue
        theirs = _config_options(theirs_config)
        # an option that only one of the two sets is a difference too
        for key in sorted(mine.keys() | theirs.keys()):
            if mine.get(key) != theirs.get(key):
                raise InitError(
                    f"{plan.cls.__name__} and {other.__name__} share the "
                    f"collection '{plan.collection_name}' but set different "
                    f"time series options: {option_name(key)} is "
                    f"{mine.get(key)!r} in {plan.cls.__name__} and "
                    f"{theirs.get(key)!r} in {other.__name__}.",
                    hint="Give the classes that share the collection the same time series options.",
                )


def nearer_last(cls: type[Document]) -> list[type[Document]]:
    chain = [
        base
        for base in cls.__mro__[1:]
        if isinstance(base, type)
        and issubclass(base, Document)
        and base is not Document
    ]
    return list(reversed(chain))


class IndexSettings(Protocol):
    """What `declared_indexes` reads of the settings of a class."""

    @property
    def indexes(self) -> list[IndexModelField]: ...

    @property
    def merge_indexes(self) -> bool: ...


def refuse_repeated_names(
    cls: type[Document], indexes: list[IndexModelField]
) -> None:
    """Two entries of one `Settings.indexes` list with one name and other
    keys: the merge would drop the first one without a word."""
    seen: dict[str, IndexModelField] = {}
    for index in indexes:
        earlier = seen.setdefault(index.name, index)
        if earlier.keys != index.keys:
            raise ModelError(
                f"two indexes of {cls.__name__} are named '{index.name}'",
                hint="Give each index its own name.",
            )


def refuse_marks_in_structures(
    cls: type[Document],
    path: str,
    annotation: Any,
    seen: tuple[type, ...] = (),
) -> None:
    """An `Indexed(...)` mark inside an embedded model, a dataclass or a
    `TypedDict` makes no index (an index is made from the fields of the
    document): refuse it, as a mark that does nothing. `path` is the dotted
    name of the field in the document. A type that cannot be read is not
    guessed and not refused."""
    for model in embedded_structures(annotation):
        if model in seen:
            continue
        # the stored path of a dict value holds the key
        at = f"{path}.<key>" if holds_in_dict(annotation, model) else path
        for name, member in structure_fields(model)[0].items():
            where = f"{model.__name__}.{name}"
            if (
                get_index_attributes(FieldInfo.from_annotation(member), where)
                is not None
            ):
                declare = (
                    "Declare the index in Settings.indexes with "
                    f"IndexModel([('{at}.{name}', 1)])"
                )
                raise ModelError(
                    f"{cls.__name__}.{path}: Indexed() on {where} has no "
                    "effect inside an embedded model",
                    hint=f"{declare}, replacing <key> with the key you index."
                    if "<key>" in at
                    else f"{declare}.",
                )
            refuse_marks_in_structures(
                cls, f"{at}.{name}", member, (*seen, model)
            )


def declared_indexes(
    cls: type[Document],
    settings: IndexSettings,
    resolve: Callable[[type[Document]], IndexSettings] | None = None,
) -> list[IndexModelField]:
    settings_of = resolve or (lambda model: model.beanie_model.settings)
    refuse_repeated_names(cls, settings.indexes)
    from_fields: list[IndexModelField] = []
    for name, info in get_model_fields(cls).items():
        refuse_marks_in_structures(cls, name, info.annotation)
        attributes = get_index_attributes(info, f"{cls.__name__}.{name}")
        if attributes is None:
            continue
        index_type, options = attributes
        key = info.alias or name
        from_fields.append(
            IndexModelField(IndexModel([(key, index_type)], **options))
        )
    written = list(settings.indexes)
    if settings.merge_indexes:
        written = []
        for ancestor in nearer_last(cls):
            written = IndexModelField.merge_indexes(
                written, settings_of(ancestor).indexes
            )
        written = IndexModelField.merge_indexes(written, settings.indexes)
    return IndexModelField.merge_indexes(from_fields, written)


def _key_of(index: IndexModelField) -> tuple[tuple[str, Any], ...]:
    return tuple(index.index.document["key"].items())


def _plain_options(index: IndexModelField) -> dict[str, Any]:
    return {
        name: value
        for name, value in index.index.document.items()
        if name not in ("key", "v", "name")
    }


def collection_indexes(
    plan: ClassPlan,
    own: list[IndexModelField],
    call: CallModels | None = None,
    elsewhere: Iterable[type[Document]] = (),
) -> list[IndexModelField]:
    """All indexes declared by the classes of one collection, one entry per
    key. The same key with other options in two classes is an error. Classes
    that were set up in an earlier call only add to what is kept."""
    seen: dict[tuple, tuple[str, IndexModelField]] = {
        _key_of(index): (plan.cls.__name__, index) for index in own
    }
    resolve = call.resolve if call is not None else None
    for other, other_settings in group_members(plan, call):
        for index in declared_indexes(other, other_settings, resolve):
            key = _key_of(index)
            earlier = seen.get(key)
            if earlier is None:
                seen[key] = (other.__name__, index)
            elif _plain_options(earlier[1]) != _plain_options(index):
                fields = ", ".join(name for name, _ in key)
                raise InitError(
                    f"{earlier[0]} and {other.__name__} declare an index on "
                    f"{fields} in the collection '{plan.collection_name}' "
                    "with different options.",
                    hint="Declare the index with the same options in both classes, or in one class only.",
                )
    for other in elsewhere:
        for index in declared_indexes(other, other.beanie_model.settings):
            seen.setdefault(_key_of(index), (other.__name__, index))
    return [index for _, index in seen.values()]


def identity_of(cls: type) -> tuple[str, str]:
    """Which class it is: the module and the qualified name, so a class
    defined again after a code reload is still the same class."""
    return (cls.__module__, cls.__qualname__)


def same_class(first: type, second: type) -> bool:
    """Whether the two are one class: the one rule for it in the set up of
    classes (a class defined again after a reload is the same class)."""
    return identity_of(first) == identity_of(second)


# The independent class (not in a family) that owns a
# collection, by client, database and collection name.
_owners: dict[tuple[Any, ...], type[Document]] = {}


def clear_class_registries() -> None:
    """Forget the owners and the set-up classes of every collection."""
    _owners.clear()
    _set_up.clear()


for _name in ("_owners", "_set_up"):
    process_state.register(
        f"beanie/_odm/utils/init/class_setup.py:{_name}",
        clear_class_registries,
    )


def _independent(plan: ClassPlan) -> bool:
    return plan.top is None


def _shared_error(
    first: type[Document], second: type[Document], collection: str
) -> InitError:
    return InitError(
        f"{first.__name__} and {second.__name__} are independent classes "
        f"(not in one class family) on the same collection '{collection}'. "
        "For several schemas in one collection give them an empty root "
        "class with Settings.is_root = True and let each of them inherit "
        "it.",
        hint="Add an empty root class with Settings.is_root = True and let "
        "each of the classes inherit it.",
    )


def check_independent(
    plan: ClassPlan,
    key: tuple[Any, ...],
    call: CallModels | None,
    shared_collections: bool = False,
) -> None:
    """Two independent classes cannot share a collection in one process,
    unless the call says they may (the migration runner, whose input and
    output classes use one collection)."""
    if shared_collections or not _independent(plan):
        return
    if call is not None:
        for model, _ in call.siblings(plan):
            if call.top_of(model) is None:
                raise _shared_error(plan.cls, model, plan.collection_name)
    owner = _owners.get(key)
    if owner is not None and identity_of(owner) != identity_of(plan.cls):
        raise _shared_error(owner, plan.cls, plan.collection_name)


def own(
    plan: ClassPlan, key: tuple[Any, ...], shared_collections: bool = False
) -> None:
    """Record the independent class as the owner of its collection. A call
    that lets classes share records nothing."""
    if shared_collections or not _independent(plan):
        return
    mine = identity_of(plan.cls)
    for other_key, owner in list(_owners.items()):
        if other_key[:2] == key[:2] and identity_of(owner) == mine:
            del _owners[other_key]
    _owners[key] = plan.cls


# The classes that were set up, by database and collection, with the name of
# the class as the key: a class set up again under its name replaces the
# earlier one. Later calls of init_beanie count them when they decide which
# indexes of a collection are still declared.
_set_up: dict[tuple[Any, ...], dict[tuple[str, str], type[Document]]] = {}


def remember(key: tuple[Any, ...], cls: type[Document]) -> None:
    _set_up.setdefault(key, {})[identity_of(cls)] = cls


def classes_of(key: tuple[Any, ...]) -> list[type[Document]]:
    """The classes that were set up for the collection `key`."""
    return list(_set_up.get(key, {}).values())


def forget(
    key: tuple[Any, ...], cls: type[Document], earlier: type[Document] | None
) -> None:
    """Take a class back out, putting `earlier` in its place if there was one."""
    if earlier is None:
        _set_up.get(key, {}).pop(identity_of(cls), None)
    else:
        _set_up.setdefault(key, {})[identity_of(cls)] = earlier


def registered(
    key: tuple[Any, ...], cls: type[Document]
) -> type[Document] | None:
    return _set_up.get(key, {}).get(identity_of(cls))


def _in_group_of(model: type[Document], plan: ClassPlan) -> bool:
    """Whether the class belongs to the same class family as the class of the
    plan."""
    return (
        plan.top is not None
        and binding.family_of(model).inited
        and _family_top(model) is plan.top
    )


def earlier_classes(
    key: tuple[Any, ...], plan: ClassPlan, call: CallModels | None
) -> list[type[Document]]:
    """Classes of the same family that were set up in earlier
    calls, other than those the plan and the call already speak for.
    Independent classes that only share a collection name do not count."""
    named = {identity_of(plan.cls)}
    if call is not None:
        named.update(identity_of(model) for model in call.models)
    return [
        model
        for identity, model in _set_up.get(key, {}).items()
        if identity not in named and _in_group_of(model, plan)
    ]


class Snapshot:
    """What a class was before it was set up again, to put it back."""

    def __init__(self, plan: ClassPlan, key: tuple[Any, ...]) -> None:
        cls = plan.cls
        self.cls = cls
        self.key = key
        self.registered = registered(key, cls)
        self.owners = dict(_owners)
        self.binding = binding.bound(cls)
        self.fields = dict(get_model_fields(cls))
        self.cache = cache_state_of(cls)
        self.ancestors = [
            (ancestor, dict(binding.family_of(ancestor).children))
            for ancestor in nearer_last(cls)
            if binding.bound(ancestor) is not None
        ]
        self.actions = {
            (event, direction): list(
                ActionRegistry.get_action_list(cls, event, direction)
            )
            for event in EventTypes
            for direction in ActionDirections
        }

    def _restore_fields(self) -> None:
        # the init adds hidden fields (soft delete, embedded) and gives the
        # revision and soft delete fields their stored key; a failed init
        # puts the fields back
        cls = self.cls
        fields = get_model_fields(cls)
        # a field can be replaced by a copy with the stored key as its alias,
        # so the names alone do not tell whether the class is as it was
        if fields.keys() == self.fields.keys() and all(
            fields[name] is info for name, info in self.fields.items()
        ):
            return
        fields.clear()
        fields.update(self.fields)
        # a class with a forward reference that nothing defines stays as it
        # was: the error of the init is the one to show
        DocsRegistry.rebuild_model(cls)

    def restore(self) -> None:
        cls = self.cls
        self._restore_fields()
        binding.restore(cls, self.binding)
        for ancestor, children in self.ancestors:
            binding.set_children(ancestor, children)
        restore_cache(cls, self.cache)
        forget(self.key, cls, self.registered)
        _owners.clear()
        _owners.update(self.owners)
        ActionRegistry.clean_actions(cls)
        for (event, direction), functions in self.actions.items():
            for function in functions:
                ActionRegistry.add_action(cls, [event], direction, function)
        # the plans kept for the class (parse plan, raw decoder, Decimal128
        # walk) and the native encoder's plans are worked out again from what
        # the class is now
        forget_class_plans(cls)
