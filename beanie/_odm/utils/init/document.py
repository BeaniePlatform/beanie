import asyncio
import warnings
from collections.abc import Iterable
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import (
    CollectionInvalid,
    OperationFailure,
    PyMongoError,
)

from beanie._encryption._rows import has_queryable
from beanie._odm import binding, process_state
from beanie._odm.fields import (
    FieldHandle,
)
from beanie._odm.fields.sensitive import stored_sensitive_paths
from beanie._odm.utils.class_plans import forget_class_plans
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.encoder import (
    check_no_alias_clash,
    check_no_exclude_if,
)
from beanie._odm.utils.init import class_setup, schema
from beanie._odm.utils.init.annotated_indexes import (
    inject_embedded_fields,
    inject_soft_delete_field,
    set_effective_search_indexes,
)
from beanie._odm.utils.init.indexes import IndexSync
from beanie._odm.utils.init.link_detector import LinkDetector
from beanie._odm.utils.init.model_checks import (
    check_hidden_marker,
    check_id_annotation,
    check_method_names,
    check_nested_links,
    check_reserved_prefix,
    check_stored_file_rules,
    check_task_settings,
)
from beanie._odm.utils.init.options import InitOptions
from beanie._odm.utils.init.search_indexes import SearchIndexSync
from beanie._odm.utils.init.server_info import ServerInfo
from beanie._odm.utils.init.shared import (
    PutBack,
    check_removed_collection_class,
    init_actions,
    init_cache,
)
from beanie._odm.utils.init.stored_key_fields import (
    alias_stored_keys,
    check_family_keys,
)
from beanie._odm.utils.sensitive_namespaces import (
    register as register_sensitive,
)
from beanie.documents import Document
from beanie.exceptions import (
    InitError,
    NotSupportedError,
)

# The classes and collections that were already looked at for rows of the plain
# class name (once for each in a process).
_LOOKED_FOR_PLAIN_NAMES: set[tuple] = set()
process_state.register(
    "beanie/_odm/utils/init/document.py:_LOOKED_FOR_PLAIN_NAMES",
    _LOOKED_FOR_PLAIN_NAMES.clear,
)


# The write methods that the cascade of another document does not call on a
# linked document (it calls the private twins), and the hook event that
# replaces an override of each.
_CASCADE_SKIPS_OVERRIDE = {
    "insert": ("Insert", "WriteRules.WRITE"),
    "save": ("Insert, Save", "WriteRules.WRITE"),
    "replace": ("Replace", "WriteRules.WRITE"),
    "delete": ("Delete", "DeleteRules.DELETE_LINKS"),
    "restore": ("Restore", "RestoreRules.RESTORE_LINKS"),
}


def _warn_about_overridden_writes(cls: type[Document]) -> None:
    """One UserWarning for each write method that `cls` overrides: the
    override runs for a direct call, but not when the class is written as a
    link by the cascade of another document."""
    for method, (event, rule) in _CASCADE_SKIPS_OVERRIDE.items():
        if getattr(cls, method) is getattr(Document, method):
            continue
        name = cls.__name__
        warnings.warn(
            f"{name} overrides {method}(). It is called when you {method} a "
            f"{name} directly, but NOT when a {name} is written as a link by "
            f"the cascade of another document (link_rule={rule}). "
            f"To run code on every write, use @before_event({event}) or "
            f"@after_event({event}).",
            UserWarning,
            stacklevel=2,
        )


_UNAUTHORIZED = 13


class DocumentInitializer:
    """Everything specific to initializing `Document` subclasses -
    settings/collection/index/field/action/cache setup and the
    inheritance-chain walk that gives each concrete subclass its class id
    in the registry of binding. `Initializer` owns one of these and delegates every
    `Document`-based `init_class()` call to it."""

    def __init__(
        self,
        *,
        database: AsyncDatabase,
        options: InitOptions,
        server_info: ServerInfo,
        fields: FieldHandle | None = None,
        undo: list[PutBack] | None = None,
    ) -> None:
        # what puts back the classes this call set up, when a later class
        # fails; shared with the view initializer
        self.undo = undo if undo is not None else []
        self.options = options
        self.shared_collections = options.shared_collections
        self.manage_schema = options.manage_schema
        self.ignore_hidden_marker = options.ignore_hidden_marker
        self.strict_settings = options.strict_settings
        self.v2_compatibility = options.v2_compatibility
        self.database = database
        self.fast_start = options.fast_start
        self.skip_indexes = options.no_indexes
        self.skip_search_indexes = options.no_search_indexes
        self.allow_index_dropping = options.allow_index_dropping
        self.server_info = server_info
        self.wait_for_search_indexes = options.wait_for_search_indexes
        self.search_index_poll_interval = options.search_index_poll_interval
        self.search_index_timeout = options.search_index_timeout
        self._indexes = IndexSync(database)
        self._search = SearchIndexSync(database, options, server_info)
        self._link_detector = LinkDetector(fields)
        self.inited_classes: list[type] = []
        self._call = class_setup.CallModels(
            options.strict_settings, options.v2_compatibility
        )

    def announce(self, models: Iterable[type]) -> None:
        """Tell this initializer which classes the whole call sets up,
        before the first of them is set up. The collection of a class
        family is decided with all of them in view."""
        self._call.announce(models)

    def init_document_fields(self, cls) -> None:
        """
        Init class fields
        :return: None
        """
        self._link_detector.init_fields(cls)

    @wrap_driver_errors
    async def init_document_collection(self, cls) -> None:
        plan = class_setup.plan_of_set_up_class(cls)
        await self._ensure_time_series(plan)

    @wrap_driver_errors
    async def init_indexes(
        self, cls, allow_index_dropping: bool = False
    ) -> None:
        plan = class_setup.plan_of_set_up_class(cls)
        await self._sync_indexes(plan, allow_index_dropping)

    @wrap_driver_errors
    async def _ensure_time_series(self, plan: class_setup.ClassPlan) -> None:
        config = plan.settings.timeseries
        if config is None:
            return
        if self.fast_start:
            raise NotSupportedError(
                f"{plan.cls.__name__} sets `timeseries`, which fast_start "
                "does not support: a time series collection is decided with "
                "a round trip to the server.",
                hint="Start without fast_start for a class that has timeseries, or remove timeseries from its Settings.",
            )
        class_setup.check_time_series_group(plan, config, self._call)
        name = plan.collection_name
        if name not in self.server_info.existing_collections:
            try:
                await self.database.create_collection(
                    **config.build_query(name)
                )
            except CollectionInvalid:
                pass
            else:
                self.server_info.existing_collections.append(name)
                return
        await self._compare_time_series(plan, config)

    @wrap_driver_errors
    async def apply_schemas(self) -> None:
        """Write the `$jsonSchema` validator of each collection whose
        classes ask for it: level moderate, action error. The classes of one
        collection are decided together; the first of them (the root) decides
        whether the collection is managed."""
        groups: dict[str, list[type[Document]]] = {}
        for cls in self.inited_classes:
            if not issubclass(cls, Document):
                continue
            name = cls.beanie_model.collection_name
            if name is None:
                continue
            groups.setdefault(name, []).append(cls)
        for name, classes in groups.items():
            settings = classes[0].beanie_model.settings
            wanted = (
                self.manage_schema
                if settings.manage_schema is None
                else settings.manage_schema
            )
            if not wanted or settings.timeseries is not None:
                continue
            if self.fast_start:
                raise NotSupportedError(
                    f"{classes[0].__name__} asks for a collection schema, "
                    "which fast_start does not support: it is written with "
                    "a round trip to the server.",
                    hint="Start without fast_start, or set manage_schema=False.",
                )
            validator = schema.collection_validator(classes)
            if validator is None:
                continue
            await self._write_schema(name, validator)

    async def _write_schema(self, name: str, validator: dict) -> None:
        options: dict[str, Any] = {
            "validator": validator,
            "validationLevel": "moderate",
            "validationAction": "error",
        }
        try:
            if name in self.server_info.existing_collections:
                await self.database.command({"collMod": name, **options})
            else:
                try:
                    await self.database.create_collection(name, **options)
                except CollectionInvalid:
                    # made meanwhile, for example by the creation of an index
                    await self.database.command({"collMod": name, **options})
                self.server_info.existing_collections.append(name)
        except OperationFailure as error:
            if error.code != _UNAUTHORIZED:
                raise
            raise InitError(
                f"the database user may not write the schema of the "
                f"collection '{name}': the `collMod` right is missing.",
                hint="Give the user the collMod right, or set "
                "manage_schema=False.",
            ) from error

    async def _compare_time_series(
        self, plan: class_setup.ClassPlan, config
    ) -> None:
        name = plan.collection_name
        found = await self.database.list_collections(filter={"name": name})
        entries = [entry async for entry in found]
        options = entries[0].get("options", {}) if entries else {}
        stored = options.get("timeseries")
        if stored is None:
            raise InitError(
                f"{plan.cls.__name__} sets `timeseries`, but the collection "
                f"'{name}' already exists and is not a time series "
                "collection.",
                hint="Remove timeseries from the Settings, use another collection name, or drop the collection so that it is created again.",
            )
        stored = {**stored}
        if "expireAfterSeconds" in options:
            stored["expireAfterSeconds"] = options["expireAfterSeconds"]
        for key, wanted in class_setup.server_options(config).items():
            if stored.get(key) != wanted:
                raise InitError(
                    f"{plan.cls.__name__} sets `timeseries` with "
                    f"{class_setup.option_name(key)} {wanted!r}, but the "
                    f"collection '{name}' has {stored.get(key)!r}.",
                    hint="Change the timeseries settings to the values of the collection, or recreate the collection.",
                )

    @wrap_driver_errors
    async def _sync_indexes(
        self, plan: class_setup.ClassPlan, allow_index_dropping: bool
    ) -> None:
        own = class_setup.declared_indexes(plan.cls, plan.settings)
        everyone = class_setup.collection_indexes(
            plan,
            own,
            self._call,
            class_setup.earlier_classes(
                self._collection_key(plan), plan, self._call
            ),
        )
        await self._indexes.sync(
            plan.collection_name, own, everyone, allow_index_dropping
        )

    @wrap_driver_errors
    async def init_search_indexes(
        self, cls, allow_index_dropping: bool = False
    ) -> None:
        """Reconcile the Atlas Search indexes of `cls` in this database."""
        await self._search.reconcile(cls, allow_index_dropping)

    async def _wait_for_search_indexes(self, collection, names: set[str]):
        await self._search.wait(collection, names)

    async def prepare_document(self, cls: type[Document]) -> None:
        """
        The steps of init_document that live in the database, for a model that
        is already initialised: the time series collection, the indexes and the
        search indexes. Runs against `self.database` (for `add_database`).
        """
        await self.init_document_collection(cls)
        index_tasks = []
        if not self.skip_indexes:
            index_tasks.append(
                self.init_indexes(cls, self.allow_index_dropping)
            )
        if not self.skip_search_indexes:
            index_tasks.append(
                self.init_search_indexes(cls, self.allow_index_dropping)
            )
        await asyncio.gather(*index_tasks)

    async def init_document(self, cls: type[Document]) -> None:
        if cls is Document:
            return
        bases = class_setup.document_bases(cls)
        if len(bases) > 1:
            raise NotSupportedError(
                f"{cls.__name__} has more than one Document class as a "
                f"parent: {', '.join(base.__name__ for base in bases)}. Use "
                "at most one Document class as a parent.",
                hint="Make the class inherit from one Document class only.",
            )
        parent = bases[0]
        if parent is not Document and parent not in self.inited_classes:
            await self.init_document(parent)
        check_removed_collection_class(cls)
        if cls in self.inited_classes:
            return

        check_id_annotation(cls)
        check_hidden_marker(cls, self.ignore_hidden_marker)
        check_reserved_prefix(cls)
        check_method_names(cls)
        check_nested_links(cls)
        check_stored_file_rules(cls)
        check_task_settings(cls)
        settings = class_setup.read_settings(
            cls, self.strict_settings, self.v2_compatibility
        )
        plan = class_setup.make_plan(cls, settings, parent)
        class_setup.check_independent(
            plan,
            self._collection_key(plan),
            self._call,
            self.shared_collections,
        )
        await self._ensure_time_series(plan)
        if not (self.skip_indexes or self.fast_start):
            await self._sync_indexes(plan, self.allow_index_dropping)

        snapshot = class_setup.Snapshot(plan, self._collection_key(plan))
        try:
            self._put_in_place(plan)
            if not (self.skip_search_indexes or self.fast_start):
                await self.init_search_indexes(cls, self.allow_index_dropping)
        except BaseException:
            snapshot.restore()
            raise
        settings.freeze()
        self.undo.append(PutBack(cls, snapshot.restore))
        self.inited_classes.append(cls)
        _warn_about_overridden_writes(cls)
        await self._warn_about_rows_of_the_plain_name(plan)

    async def _warn_about_rows_of_the_plain_name(
        self, plan: class_setup.ClassPlan
    ) -> None:
        """A child of a class family stores `Root.Child` as its class value
        unless it sets `class_value`. Rows that Beanie 2 wrote for a member
        of a union document hold the plain name or the member's `Settings.name`
        alias, and the child would read none of them without a word. One look
        per candidate, once for each class and collection in a process, never
        longer than two seconds; a failed look says nothing."""
        if (
            plan.parent is None
            or plan.own_class_id_value is not None
            or self.fast_start
            # a read before the collection is made would teach the driver
            # that it is a plain one, and it would write plain values
            or has_queryable(plan.cls)
        ):
            return
        candidates: list[str] = []
        if plan.own_name and plan.own_name != plan.class_id:
            candidates.append(plan.own_name)
        plain = plan.cls.__name__
        if plain != plan.class_id and plain not in candidates:
            candidates.append(plain)
        settings = plan.settings
        for candidate in candidates:
            looked = (self._collection_key(plan), candidate)
            if looked in _LOOKED_FOR_PLAIN_NAMES:
                continue
            _LOOKED_FOR_PLAIN_NAMES.add(looked)
            try:
                found = await plan.cls.get_pymongo_collection().find_one(
                    {settings.class_key: candidate},
                    projection={"_id": 1},
                    max_time_ms=2000,
                )
            except PyMongoError:
                continue
            if found is not None:
                warnings.warn(
                    f"The collection '{plan.collection_name}' holds rows with "
                    f"the class value '{candidate}' in "
                    f"'{settings.class_key}', and {plain} reads the class "
                    f"value '{plan.class_id}' only. Rows written for a member "
                    f"of a Beanie 2 union document have the plain name or "
                    f"collection alias. To read them set class_value = "
                    f"'{candidate}' in the Settings of {plain}.",
                    UserWarning,
                    stacklevel=2,
                )

    def _collection_key(self, plan: class_setup.ClassPlan) -> tuple:
        client = self.database.client
        return (id(client), self.database.name, plan.collection_name)

    def _register_sensitive_paths(self, cls, collection_name: str) -> None:
        """Tell the wrapper of driver errors which stored paths of the
        collection are Sensitive."""
        stored = stored_sensitive_paths(cls)
        if stored:
            register_sensitive(self.database.name, collection_name, stored)

    def _put_in_place(self, plan: class_setup.ClassPlan) -> None:
        cls = plan.cls
        check_no_exclude_if(cls)
        check_no_alias_clash(cls)
        class_setup.remember(self._collection_key(plan), cls)
        class_setup.own(
            plan, self._collection_key(plan), self.shared_collections
        )
        settings = plan.settings
        settings.bind_database(self.database)
        collection_name = plan.collection_name
        settings.name = collection_name
        settings.bind_collection(self.database[collection_name])
        settings.class_value = plan.own_class_id_value
        binding.publish_class(
            cls,
            settings,
            binding.major_version(self.server_info.database_major_version),
            has_soft_delete=settings.use_soft_delete,
            class_id=plan.class_id,
            parent=plan.parent,
            inited=plan.top is not None,
        )
        if plan.parent is not None and plan.class_id is not None:
            plan.parent._add_child(plan.class_id, cls)

        self._register_sensitive_paths(cls, collection_name)
        inject_embedded_fields(cls)
        inject_soft_delete_field(cls)
        alias_stored_keys(cls)
        if not self.shared_collections:  # a migration renames keys in place
            check_family_keys(
                cls, class_setup.classes_of(self._collection_key(plan))
            )
        self.init_document_fields(cls)
        set_effective_search_indexes(cls)
        init_cache(cls)
        init_actions(cls)
        forget_class_plans(cls)
        # a read of a class above it plans by the classes below it
        for ancestor in class_setup.nearer_last(cls):
            forget_class_plans(ancestor)
