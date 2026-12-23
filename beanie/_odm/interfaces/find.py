from collections.abc import Mapping
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    TypeVar,
    Unpack,
    cast,
    overload,
)

from pydantic import (
    BaseModel,
)

from beanie._odm.cache import invalidate_collection
from beanie._odm.database_context import collection_of, resolve_database
from beanie._odm.enums import OnError
from beanie._odm.queries.find import FindMany, FindOne
from beanie._odm.queries.find_options import (
    FindOneOptions,
    FindOptions,
    ReadOptions,
)
from beanie._odm.queries.scope import soft_delete_update
from beanie._odm.queries.sort_keys import SortKey
from beanie._odm.utils.driver_errors import wrap_driver_errors
from beanie._odm.utils.driver_options import wrapping_unknown_options
from beanie._odm.utils.query_checks import (
    check_find_arguments,
    check_projection_model,
)

if TYPE_CHECKING:
    from beanie._odm.namespaces import NameGroup
    from beanie.documents import Document

DocumentProjectionType = TypeVar("DocumentProjectionType", bound=BaseModel)
FindType = TypeVar("FindType", bound="FindModelInterface")


def _checked(options: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments that `check_find_arguments` looks at, with the default
    of each one that is not given."""
    return {
        "session": options.get("session"),
        "ignore_cache": options.get("ignore_cache", False),
        "fetch_links": options.get("fetch_links", False),
        "with_children": options.get("with_children", False),
        "with_deleted": options.get("with_deleted", False),
        "nesting_depth": options.get("nesting_depth"),
        "nesting_depths_per_field": options.get("nesting_depths_per_field"),
    }


class _FindImplementation:
    """
    The runtime shared by the typed find interfaces below: building the
    FindOne / FindMany query objects and the class-id filter. It carries no
    public find API of its own - Document and View get
    `FindModelInterface`, with signatures typed for what that kind of model
    can return.
    """

    # Customization
    # Query builders could be replaced in the inherited classes
    _find_one_query_class: ClassVar[type[Any]] = FindOne
    _find_many_query_class: ClassVar[type[Any]] = FindMany

    # the group that holds the work of the flat names below
    beanie_model: "ClassVar[NameGroup[Any]]"

    @classmethod
    def _build_find_one(
        cls,
        *conditions: Mapping[Any, Any],
        projection_model: type[BaseModel] | None,
        **options: Unpack[FindOneOptions],
    ) -> FindOne[Any]:
        check_projection_model("projection_model=", projection_model)
        check_find_arguments(conditions, **_checked(options))
        return cls._find_one_query_class(
            document_model=cls, many_query_class=cls._find_many_query_class
        ).find_one(*conditions, projection_model=projection_model, **options)

    @classmethod
    def _build_find_many(
        cls,
        *conditions: Mapping[Any, Any],
        projection_model: type[BaseModel] | None,
        **options: Unpack[FindOptions],
    ) -> FindMany[Any]:
        check_projection_model("projection_model=", projection_model)
        check_find_arguments(conditions, **_checked(options))
        return cls._find_many_query_class(document_model=cls).find_many(
            *conditions, projection_model=projection_model, **options
        )

    # The models that use soft delete (`Settings.use_soft_delete`, read from
    # `binding.has_soft_delete`) hide deleted documents in their find methods.
    # `with_deleted=True` is accepted by every model; it changes nothing for
    # one without soft delete.

    @classmethod
    def _soft_delete_update(cls) -> dict[str, Any] | None:
        """The update a delete on a query of this model runs instead of
        removing rows. None: rows are removed. With soft delete it stamps
        the deleted mark."""
        return soft_delete_update(cast("type[Document]", cls))


class FindModelInterface(_FindImplementation, BaseModel):
    """find API of Document and View: results are typed as the model itself."""

    @classmethod
    async def clear_cache(cls) -> None:
        """
        Make every cached query result of this model stale, also those stored
        by other processes in a shared cache server. Beanie does this by
        itself after a write it makes; call it after a transaction was
        committed, after a change made by another program, or after a
        migration. Does nothing when the model does not use the cache. Raises
        `CacheBackendError` when the cache backend (built-in server cache or
        custom) fails to invalidate.
        """
        await invalidate_collection(
            cls.beanie_model.settings.name,
            resolve_database(cls).name,
            strict=True,
        )

    @overload
    @classmethod
    def find_one(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: None = None,
        **options: Unpack[FindOneOptions],
    ) -> FindOne[FindType]: ...

    @overload
    @classmethod
    def find_one(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: type["DocumentProjectionType"],
        **options: Unpack[FindOneOptions],
    ) -> FindOne["DocumentProjectionType"]: ...

    @classmethod
    def find_one(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: type["DocumentProjectionType"] | None = None,
        **options: Unpack[FindOneOptions],
    ) -> FindOne[FindType] | FindOne["DocumentProjectionType"]:
        """
        Create a query for a single document.

            user = await User.find_one(User.email == "ann@example.com")

        :param conditions: search conditions, as mappings or expressions
        :param projection_model: the model that the result is shaped into
        :param options: the options of a find of one (`FindOneOptions`): `session`,
            `ignore_cache`, `fetch_links`, `with_children`, `with_deleted`,
            `nesting_depth`, `nesting_depths_per_field`, `skip` and `sort`
            (a `limit` is refused: it reads one document). `with_deleted` includes rows
            flagged as deleted, and with `fetch_links` also deleted linked
            documents; a model without soft delete is read as usual. A name
            that is not in the list goes to the driver
        :return: a lazy FindOne query; awaiting it gives the document, or None
            when nothing matches
        """
        return cls._build_find_one(
            *conditions, projection_model=projection_model, **options
        )

    @overload
    @classmethod
    def find_many(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: None = None,
        **options: Unpack[FindOptions],
    ) -> FindMany[FindType]: ...

    @overload
    @classmethod
    def find_many(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: type["DocumentProjectionType"],
        **options: Unpack[FindOptions],
    ) -> FindMany["DocumentProjectionType"]: ...

    @classmethod
    def find_many(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: type["DocumentProjectionType"] | None = None,
        **options: Unpack[FindOptions],
    ) -> FindMany[FindType] | FindMany["DocumentProjectionType"]:
        """
        Create a query for many documents.

        The query is lazy: iterate over it, call `to_list()` on it to get the
        documents, or chain more calls on it.

            posts = await Post.find_many(
                Post.views > 100, sort="-views", limit=5
            ).to_list()

        :param conditions: search conditions, as mappings or expressions
        :param projection_model: the model that the results are shaped into
        :param options: the options of a find (`FindOptions`): `session`,
            `ignore_cache`, `fetch_links`, `with_children`, `with_deleted`,
            `nesting_depth`, `nesting_depths_per_field`, and for a find of
            many `skip`, `limit` and `sort`. `with_deleted` includes rows
            flagged as deleted, and with `fetch_links` also deleted linked
            documents; a model without soft delete is read as usual. A name
            that is not in the list goes to the driver
        :return: a lazy FindMany query; iterate over it with `async for`, or
            call `to_list()` to get the documents
        """
        return cls._build_find_many(
            *conditions, projection_model=projection_model, **options
        )

    @overload
    @classmethod
    def find(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: None = None,
        **options: Unpack[FindOptions],
    ) -> FindMany[FindType]: ...

    @overload
    @classmethod
    def find(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: type["DocumentProjectionType"],
        **options: Unpack[FindOptions],
    ) -> FindMany["DocumentProjectionType"]: ...

    @classmethod
    def find(
        cls: type[FindType],
        *conditions: Mapping[Any, Any],
        projection_model: type["DocumentProjectionType"] | None = None,
        **options: Unpack[FindOptions],
    ) -> FindMany[FindType] | FindMany["DocumentProjectionType"]:
        # pymongo-style alias for find_many - a real dynamic delegate via
        # cls.find_many(...), not a captured reference to this class's
        # own find_many. A plain `find = find_many` binding here would
        # copy a direct reference to *this exact* function object, which
        # a subclass overriding find_many (e.g. a soft delete model's
        # extra filter) can never redirect - `find()` would keep running
        # this base implementation forever, silently skipping whatever
        # the override adds. Routing through `cls.find_many(...)` re-does
        # the attribute lookup at call time against the actual calling
        # class, exactly like find_all()/all() already correctly do
        # below (find_all's own body already calls cls.find_many, so
        # aliasing *it* was always safe - only aliasing find_many itself
        # wasn't).
        return cls.find_many(
            *conditions, projection_model=projection_model, **options
        )

    @overload
    @classmethod
    def find_all(
        cls: type[FindType],
        *,
        skip: int | None = None,
        limit: int | None = None,
        sort: SortKey | None = None,
        projection_model: None = None,
        on_error: OnError | None = None,
        **options: Unpack[ReadOptions],
    ) -> FindMany[FindType]: ...

    @overload
    @classmethod
    def find_all(
        cls: type[FindType],
        *,
        skip: int | None = None,
        limit: int | None = None,
        sort: SortKey | None = None,
        projection_model: type["DocumentProjectionType"],
        on_error: OnError | None = None,
        **options: Unpack[ReadOptions],
    ) -> FindMany["DocumentProjectionType"]: ...

    @classmethod
    def find_all(
        cls: type[FindType],
        *,
        skip: int | None = None,
        limit: int | None = None,
        sort: SortKey | None = None,
        projection_model: type["DocumentProjectionType"] | None = None,
        on_error: OnError | None = None,
        **options: Unpack[ReadOptions],
    ) -> FindMany[FindType] | FindMany["DocumentProjectionType"]:
        """
        Create a query for all the documents of the model.

        It takes the same parameters as `find_many`, without the conditions.

            everything = await Post.find_all(sort="title").to_list()

        :param skip: rows to pass over first
        :param limit: a cap on how many results come back
        :param sort: orders the results: one field name, or several
            (field, direction) pairs
        :param projection_model: the model that the results are shaped into
        :param options: the options of a find (`FindOptions`): `session`,
            `ignore_cache`, `fetch_links`, `with_children`, `with_deleted`,
            `nesting_depth`, `nesting_depths_per_field`, and for a find of
            many `skip`, `limit` and `sort`. `with_deleted` includes rows
            flagged as deleted, and with `fetch_links` also deleted linked
            documents; a model without soft delete is read as usual. A name
            that is not in the list goes to the driver
        :return: a lazy FindMany query; iterate over it with `async for`, or
            call `to_list()` to get the documents
        """
        find_options: FindOptions = {
            **options,
            "skip": skip,
            "limit": limit,
            "sort": sort,
        }
        if on_error is not None:
            find_options["on_error"] = on_error
        if projection_model is None:
            return cls.find_many({}, **find_options)
        return cls.find_many(
            {},
            projection_model=projection_model,
            **find_options,
        )

    # pymongo-style alias for find_all - a plain reference (unlike
    # `find` above) is safe here, because find_all's own body already
    # calls `cls.find_many(...)` internally rather than doing the query
    # construction itself - that dynamic lookup is what makes a
    # subclass's find_many override apply, regardless of which name
    # (find_all or all) was used to reach it.
    all = find_all

    @classmethod
    async def count(cls, **options: Unpack[ReadOptions]) -> int:
        """
        Number of documents in the collections
        The same as find_all().count()

        :param options: the options of a find (`ReadOptions`); `session`,
            `with_children` and `with_deleted` are the ones that matter
        :return: int
        """
        return await cls.find_all(**options).count()

    @classmethod
    @wrap_driver_errors
    async def estimated_count(
        cls,
        max_time_ms: int | None = None,
        **pymongo_kwargs: Any,
    ) -> int:
        """
        Fast approximate document count read from collection metadata.

        Follows the active `Database` context block when one is open, else the
        model's default database.

        :param max_time_ms: optional server time limit in milliseconds
        :param pymongo_kwargs: extra PyMongo `estimated_document_count` options
        :return: int
        """
        collection = collection_of(cls, resolve_database(cls))
        options: dict[str, Any] = dict(pymongo_kwargs)
        if max_time_ms is not None:
            options["maxTimeMS"] = max_time_ms
        with wrapping_unknown_options("estimated_count()", options):
            return int(await collection.estimated_document_count(**options))
