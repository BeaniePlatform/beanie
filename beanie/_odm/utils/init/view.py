import inspect
import logging
from collections.abc import Iterable
from types import EllipsisType
from typing import Any

import bson
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import OperationFailure

from beanie._deprecation import warn_deprecated
from beanie._odm import binding
from beanie._odm.cache import cache_state_of, restore_cache
from beanie._odm.enums import ViewChange
from beanie._odm.fields import FieldHandle
from beanie._odm.utils.error_context import E, with_place
from beanie._odm.utils.init.link_detector import LinkDetector
from beanie._odm.utils.init.model_checks import (
    check_nested_links,
    check_reserved_prefix,
)
from beanie._odm.utils.init.server_info import ServerInfo
from beanie._odm.utils.init.shared import (
    PutBack,
    build_view_settings,
    init_cache,
    settings_attributes,
)
from beanie._odm.utils.inner_class import inner_class, own_inner_class
from beanie._odm.views import View
from beanie.documents import Document
from beanie.exceptions import InitError, NotSupportedError, ViewChangedError

logger = logging.getLogger(__name__)

_NAMESPACE_EXISTS = 48


def _declared_name(model: type) -> str:
    """The collection name a model declares: `Settings.name`, else the class
    name (the default of both documents and views)."""
    declared = settings_attributes(inner_class(model, "Settings")).get("name")
    return declared if isinstance(declared, str) else model.__name__


def _owns_its_collection(model: type) -> bool:
    """A document below another document shares the collection of its root,
    unless it names a collection of its own."""
    if not issubclass(model, Document):
        return True
    own_settings = own_inner_class(model, "Settings")
    if own_settings is not None and "name" in vars(own_settings):
        return True
    return not any(
        base is not Document and issubclass(base, Document)
        for base in model.__mro__[1:]
    )


def _view_definition(view: type) -> tuple[Any, Any]:
    """What makes a view the one it is: its source and its pipeline."""
    attributes = settings_attributes(inner_class(view, "Settings"))
    source = attributes.get("source")
    if isinstance(source, type):
        source = _declared_name(source)
    return source, attributes.get("pipeline")


def check_view_names(models: Iterable[type]) -> None:
    """A view name that another model of the call takes is refused before
    anything is done in the database: a document and a view cannot have one
    collection name, and two views with one name must declare the same
    view."""
    owners: dict[str, type] = {}
    for model in models:
        if not _owns_its_collection(model):
            continue
        name = _declared_name(model)
        earlier = owners.setdefault(name, model)
        if earlier is model:
            continue
        if not (issubclass(model, View) or issubclass(earlier, View)):
            # two documents: class_setup decides (shared_collections)
            continue
        if issubclass(model, View) and issubclass(earlier, View):
            if _view_definition(model) == _view_definition(earlier):
                continue
        raise InitError(
            f"{earlier.__name__} and {model.__name__} both use the "
            f"collection name {name!r}, and at least one of them is a view. "
            f"A view needs a name of its own, and two views with one name "
            f"must have the same source and pipeline.",
            hint="Give one of them another Settings.name.",
        )


def resolve_view_change(
    on_view_change: "ViewChange | str | EllipsisType" = ...,
    recreate_views: bool = False,
    stacklevel: int = 3,
) -> ViewChange:
    """The one choice for a view that is not as declared. `on_view_change` is
    the switch; `recreate_views=True` is the old name of
    `ViewChange.RECREATE`: it works, warns, and cannot be given with another
    choice."""
    if isinstance(on_view_change, EllipsisType):
        explicit = False
        mode = ViewChange.RAISE
    else:
        explicit = True
        try:
            mode = ViewChange(on_view_change)
        except ValueError:
            allowed = ", ".join(repr(member.value) for member in ViewChange)
            raise InitError(
                f"on_view_change must be a ViewChange member or one of "
                f"{allowed}, got {on_view_change!r}",
                hint="Pass on_view_change=ViewChange.RECREATE (or a text from the list in the message).",
            ) from None
    if not recreate_views:
        return mode
    if explicit and mode is not ViewChange.RECREATE:
        raise InitError(
            f"recreate_views=True means on_view_change=ViewChange.RECREATE, "
            f"but on_view_change is {mode.value!r}. Give only "
            "on_view_change.",
            hint="Remove recreate_views and pass only on_view_change=ViewChange.RECREATE.",
        )
    warn_deprecated(
        "init_beanie(recreate_views=True)",
        "init_beanie(on_view_change=ViewChange.RECREATE)",
        stacklevel=stacklevel,
    )
    return ViewChange.RECREATE


def _same_stage(stage: Any) -> Any:
    """`stage` with the spelling the server may change to another one of
    the same meaning: `$set` is `$addFields`, `$replaceWith: X` is
    `$replaceRoot: {newRoot: X}`. Stages inside `$lookup`, `$unionWith`
    and `$facet` are looked at the same way."""
    if isinstance(stage, list):
        return [_same_stage(item) for item in stage]
    if not isinstance(stage, dict):
        return stage
    result: dict[str, Any] = {}
    for key, value in stage.items():
        value = _same_stage(value)
        if key == "$set":
            result["$addFields"] = value
        elif key == "$replaceWith":
            result["$replaceRoot"] = {"newRoot": value}
        else:
            result[key] = value
    return result


class ViewInitializer:
    """Everything specific to initializing `View` subclasses - settings/
    collection/field/cache setup and (re)creating the underlying MongoDB
    view. `Initializer` owns one of these and delegates every
    `View`-based `init_class()` call to it."""

    def __init__(
        self,
        *,
        database: AsyncDatabase,
        fast_start: bool,
        server_info: ServerInfo,
        strict_settings: bool = True,
        on_view_change: "ViewChange | str" = ViewChange.RAISE,
        fields: FieldHandle | None = None,
        undo: list[PutBack] | None = None,
    ) -> None:
        # what puts back the classes this call set up, when a later class
        # fails; shared with the document initializer
        self.undo = undo if undo is not None else []
        self.on_view_change = resolve_view_change(on_view_change)
        self.strict_settings = strict_settings
        self.database = database
        self.fast_start = fast_start
        self.server_info = server_info
        self._link_detector = LinkDetector(fields)

    def init_view_fields(self, cls: type[View]) -> None:
        """
        Init class fields
        :return: None
        """

        self._link_detector.init_fields(cls)

    def init_view_collection(self, cls: type[View]) -> None:
        """
        Init collection for View

        :param cls:
        :return:
        """
        view_settings = cls.beanie_model.settings

        if view_settings.name is None:
            view_settings.name = cls.__name__

        if inspect.isclass(view_settings.source):
            # A View's source class is always an already-initialized
            # Document by the time a View referencing it gets init'd.
            source_class: Any = view_settings.source
            view_settings.source = (
                source_class.beanie_model.collection_name or ""
            )

        view_settings.bind_database(self.database)
        view_settings.bind_collection(self.database[view_settings.name])

    async def init_view(self, cls: type[View]) -> None:
        """
        Init View-based class

        :param cls:
        :return:
        """
        if self.fast_start:
            raise NotSupportedError(
                f"{cls.__name__}: fast_start is not compatible with View "
                "classes - materializing a view is inherently a server "
                "round-trip. Use a regular init_beanie() call "
                "(fast_start=False) for this model.",
                hint="Call init_beanie without fast_start for a model that has a View class.",
            )
        check_reserved_prefix(cls)
        check_nested_links(cls)
        cls_settings = build_view_settings(cls, strict=self.strict_settings)
        before = binding.bound(cls)
        cache = cache_state_of(cls)

        def put_back() -> None:
            binding.restore(cls, before)
            restore_cache(cls, cache)

        # a view that fails to start is not left set up
        try:
            binding.publish(
                cls,
                cls_settings,
                binding.major_version(self.server_info.database_major_version),
            )
            self.init_view_collection(cls)
            self.init_view_fields(cls)
            init_cache(cls)

            self._check_native_uuid(cls)
            await self._ensure_view(cls)
        except BaseException:
            put_back()
            raise
        cls.beanie_model.settings.freeze()
        self.undo.append(PutBack(cls, put_back))

    def _check_native_uuid(self, cls: type[View]) -> None:
        """A native `uuid.UUID` in the pipeline of a view needs a client with
        a `uuidRepresentation`; without one the driver raises a bare
        ValueError.

        Temporary guard: once the driver accepts native UUIDs in view
        pipelines without an explicit `uuidRepresentation`, this check can be
        removed."""
        try:
            bson.encode(
                {"p": cls.beanie_model.settings.pipeline},
                codec_options=self.database.codec_options,
            )
        except ValueError as error:
            if "native uuid.UUID" not in str(error):
                raise
            raise InitError(
                f"{cls.__name__}: the pipeline of the view holds a native "
                "uuid.UUID, and the client has no uuidRepresentation, so "
                "the driver cannot encode it",
                hint="Set uuidRepresentation on the client, for example "
                "AsyncMongoClient(url, uuidRepresentation='standard'), or "
                "write the value as bson.Binary.from_uuid(value).",
            ) from error

    async def _ensure_view(self, cls: type[View]) -> None:
        """Create the view in `self.database` unless it is there already."""
        name = cls.beanie_model.settings.name or cls.__name__
        existing = self.server_info.existing_collections
        if name not in existing:
            try:
                await self._create_view(cls, name, drop=False)
            except OperationFailure as error:
                # the list was read at the start of the call: what has the
                # name now may be a collection or another view
                if error.code != _NAMESPACE_EXISTS:
                    raise
                existing.append(name)
                await self._check_stored_view(cls, name)
                return
            existing.append(name)
            return
        await self._check_stored_view(cls, name)

    async def _create_view(
        self, cls: type[View], name: str, drop: bool
    ) -> None:
        if drop:
            await self.database[name].drop()

        await self.database.command(
            {
                "create": name,
                "viewOn": cls.beanie_model.settings.source,
                "pipeline": cls.beanie_model.settings.pipeline,
            },
            codec_options=self.database.codec_options,
        )

    async def _stored_view(self, name: str) -> dict[str, Any] | None:
        """The options of the view `name` in the database, or None if what
        has that name is not a view."""
        cursor = await self.database.list_collections(filter={"name": name})
        async for entry in cursor:
            if entry.get("type") == "view":
                return dict(entry.get("options", {}))
        return None

    @staticmethod
    def _not_a_view(view: type[View], name: str) -> str:
        return (
            f"{view.__name__}: '{name}' exists in the database and is not "
            "a view. Beanie never drops a plain collection; rename the "
            "view or the collection."
        )

    async def _check_stored_view(self, cls: type[View], name: str) -> None:
        """The view is there already: is it the one the class declares?
        What happens when it is not is chosen with `on_view_change`."""
        settings = cls.beanie_model.settings
        stored = await self._stored_view(name)
        if stored is None:
            raise self._placed(
                ViewChangedError(
                    self._not_a_view(cls, name),
                    hint="Rename the view (Settings.name) or the collection; Beanie never drops a plain collection.",
                ),
                cls,
            )
        differences = []
        if stored.get("viewOn") != settings.source:
            differences.append(
                f"source: stored '{stored.get('viewOn')}', "
                f"declared '{settings.source}'"
            )
        # encoded as the create command was (the options of the database), and
        # read back as list_collections gives the stored pipeline (the default
        # options: a UUID is a Binary, a datetime has no zone), so that the
        # two are made alike
        declared = bson.decode(
            bson.encode(
                {"p": settings.pipeline},
                codec_options=self.database.codec_options,
            )
        )["p"]
        # compared as BSON, which keeps the order of the keys of a stage
        # (the order of a `$project` or a `$group` can change the result);
        # a dict comparison ignores key order
        if bson.encode(
            {"p": _same_stage(list(stored.get("pipeline", [])))}
        ) != bson.encode({"p": _same_stage(declared)}):
            differences.append(
                f"pipeline: stored {stored.get('pipeline')}, "
                f"declared {declared}"
            )
        if not differences:
            return
        what = f"{cls.__name__}: the view '{name}' is not as declared ("
        what += "; ".join(differences) + ")."
        if self.on_view_change is ViewChange.RECREATE:
            await self._create_view(cls, name, drop=True)
        elif self.on_view_change is ViewChange.WARN:
            logger.warning(
                "%s The old view stays in use "
                "(on_view_change=ViewChange.WARN).",
                what,
            )
        else:
            raise self._placed(
                ViewChangedError(
                    f"{what} Start with init_beanie(..., on_view_change="
                    "ViewChange.RECREATE) to build it again, or "
                    "on_view_change=ViewChange.WARN to go on with the old one.",
                    hint="Start with on_view_change=ViewChange.RECREATE to build the view again, or WARN to go on with the old one.",
                ),
                cls,
            )

    def _placed(self, error: E, cls: type[View]) -> E:
        """`error` with the database and the collection of the view."""
        return with_place(error, model=cls, database=self.database)

    async def prepare_view(self, cls: type[View]) -> None:
        """The view of an initialised class in `self.database`."""
        await self._ensure_view(cls)
